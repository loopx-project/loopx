"""Private stdio transport from one Workbench adapter to the shared OAR daemon."""

from __future__ import annotations

import json
import sys
import threading
import time
from collections.abc import Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager, suppress
from functools import partial
from pathlib import Path
from typing import TextIO
from uuid import uuid4

# The Workbench launcher supplies this installed script to Python -I. Source
# checkouts and wheels must import the same Core that selected the interpreter.
if __name__ == "__main__" and not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from loopx.hosts.oar_client import (
    OarHostError,
    OarSessionClient,
    read_public_oar_status,
)

_OPEN_FIELDS = {
    "runtimeId",
    "cwd",
    "permissionMode",
    "executablePath",
    "launchArgs",
    "env",
    "model",
    "effort",
    "resume",
    "fork",
    "cursorSdkModule",
    "retainedBytes",
}
_PROMPT_JOIN_TIMEOUT_SECONDS = 2.0


class _OutputClosedError(Exception):
    """Raised when the stdio writer is closed or its peer pipe has broken."""


def serve(client: OarSessionClient, reader: TextIO, writer: TextIO) -> None:
    """The pipe owns one native session; EOF releases it without stopping the host."""
    key: str | None = None
    native_id: str | None = None
    prompt_done = threading.Event()
    prompt_done.set()
    prompt_thread: threading.Thread | None = None
    dispatch_lock = threading.Lock()
    turn_id: str | None = None
    sent = False
    cancelled = False
    output_lock = threading.Lock()
    status_reader = ThreadPoolExecutor(max_workers=1)
    pending_status: Future[dict[str, object] | None] | None = None

    def write(frame: dict[str, object]) -> None:
        payload = json.dumps({"jsonrpc": "2.0", **frame}, separators=(",", ":")) + "\n"
        with output_lock:
            try:
                writer.write(payload)
                writer.flush()
            except (BrokenPipeError, OSError, ValueError) as exc:
                raise _OutputClosedError from exc

    def error(request_id: object, exc: Exception) -> None:
        code = (
            exc.code
            if isinstance(exc, OarHostError)
            else "workbench_oar_request_failed"
        )
        write(
            {
                "id": request_id,
                "error": {
                    "code": -32000,
                    "message": str(exc),
                    "data": {"reason": code},
                },
            }
        )

    def read_status(session_key: str) -> dict[str, object] | None:
        return read_public_oar_status(client, session_key, timeout=5.0)

    def return_status(
        request_id: int, future: Future[dict[str, object] | None]
    ) -> None:
        with suppress(_OutputClosedError):
            try:
                result = future.result()
            except (KeyError, OSError, RuntimeError, TypeError, ValueError) as exc:
                error(request_id, exc)
            else:
                write({"id": request_id, "result": result})

    def emit_event(event: dict[str, object]) -> None:
        with suppress(_OutputClosedError):
            write({"method": "event", "params": event})

    def close_owned(session_key: str) -> None:
        # Bounded control operations use a dedicated connection to the attached
        # host; a stalled telemetry response cannot hold up Stop or release.
        client.close_session(session_key, existing_host_only=True, timeout=30.0)

    @contextmanager
    def dispatch_guard() -> Iterator[None]:
        nonlocal sent
        with dispatch_lock:
            if cancelled:
                raise OarHostError(
                    "cancelled_before_send", "Prompt cancelled before dispatch"
                )
            yield
            sent = True

    def cancel(session_key: str) -> dict[str, object]:
        nonlocal cancelled
        inactive: dict[str, object] = {"outcome": {"kind": "rejected", "code": "no_active_turn"}}
        with dispatch_lock:
            if prompt_done.is_set() or turn_id is None:
                return inactive
            cancelled = True
            if not sent:
                return {"outcome": {"kind": "accepted"}}
        # The control socket can reach the host before the prompt socket. Only
        # retry no_active_turn while this pipe still owns that specific prompt.
        deadline = time.monotonic() + 2
        while True:
            try:
                reply = client.abort(session_key, expected_turn_id=turn_id, timeout=30.0)
            except OarHostError as exc:
                if exc.code == "oar_turn_mismatch":
                    return inactive
                raise
            outcome = reply.get("outcome")
            if (
                not isinstance(outcome, dict)
                or outcome.get("code") != "no_active_turn"
                or prompt_done.wait(0.025)
            ):
                return reply
            if time.monotonic() >= deadline:
                raise OarHostError(
                    "abort_unconfirmed", "OAR did not confirm cancellation"
                )

    def prompt(request_id: int, session_key: str, params: dict[str, object]) -> None:
        try:
            result = client.prompt_stream(
                {"sessionKey": session_key, **params},
                timeout=None,
                launch_guard=dispatch_guard,
                on_event=emit_event,
            )
            response: dict[str, object] = {"id": request_id, "result": result}
        except OarHostError as exc:
            if exc.code == "cancelled_before_send":
                response = {
                    "id": request_id,
                    "result": {
                        "kind": "interrupted",
                        "native_session_id": native_id,
                        "outcome": {"kind": "aborted"},
                    },
                }
            else:
                response = {
                    "id": request_id,
                    "error": {
                        "code": -32000,
                        "message": str(exc),
                        "data": {"reason": exc.code},
                    },
                }
        except (OSError, RuntimeError, ValueError) as exc:
            response = {
                "id": request_id,
                "error": {"code": -32000, "message": str(exc)},
            }
        prompt_done.set()
        with suppress(_OutputClosedError):
            write(response)

    try:
        for line in reader:
            request_id = None
            try:
                frame = json.loads(line)
                if not isinstance(frame, dict) or type(frame.get("id")) is not int:
                    raise ValueError("A numeric request id is required")
                request_id = frame["id"]
                method, params = frame.get("method"), frame.get("params", {})
                if not isinstance(params, dict):
                    raise TypeError("OAR request parameters must be an object")
                if method == "open":
                    if key is not None or params.keys() - _OPEN_FIELDS:
                        raise ValueError("Invalid Workbench OAR open request")
                    if params.get(
                        "permissionMode"
                    ) != "unrestricted_explicit" or not isinstance(
                        params.get("env"), dict
                    ):
                        raise ValueError(
                            "Workbench requires an explicit full-access session and its account environment"
                        )
                    resume = params.get("resume")
                    forking = "fork" in params
                    if forking and (not isinstance(params["fork"], dict) or not isinstance(resume, str) or not resume):
                        raise ValueError("Forking requires a source native session id and fork options")
                    opened = client.open_session(
                        {**params, "workbenchEnvironment": True}
                    )
                    session_key = opened["session_key"]
                    if not isinstance(session_key, str) or not session_key:
                        raise ValueError("OAR did not return a session key")
                    observed_id = opened.get("native_session_id")
                    wrong_identity = observed_id == resume if forking else resume and observed_id != resume
                    if (
                        not isinstance(observed_id, str)
                        or not observed_id
                        or wrong_identity
                        or not isinstance(opened.get("capabilities"), dict)
                    ):
                        close_owned(session_key)
                        raise ValueError(
                            "OAR did not confirm the requested native session identity or capabilities"
                        )
                    key = session_key
                    native_id = observed_id
                    result = {
                        name: opened[name]
                        for name in ("native_session_id", "capabilities")
                    }
                elif method == "close":
                    if key:
                        close_owned(key)
                        key = None
                    write({"id": request_id, "result": {}})
                    break
                elif key is None:
                    raise ValueError("No OAR session is open")
                elif method == "prompt":
                    if params.keys() - {"input", "images", "inputId"}:
                        raise ValueError("Invalid Workbench OAR prompt")
                    if not prompt_done.is_set():
                        raise OarHostError(
                            "oar_session_busy", "OAR prompt already in progress"
                        )
                    with dispatch_lock:
                        cancelled = sent = False
                    turn_id = uuid4().hex
                    params = {**params, "turnId": turn_id}
                    prompt_done.clear()
                    prompt_thread = threading.Thread(
                        target=prompt, args=(request_id, key, params), daemon=True
                    )
                    prompt_thread.start()
                    continue
                elif method == "abort":
                    result = cancel(key)
                elif method == "status":
                    if pending_status is None or pending_status.done():
                        pending_status = status_reader.submit(read_status, key)
                    pending_status.add_done_callback(partial(return_status, request_id))
                    continue
                else:
                    raise ValueError("Unknown Workbench OAR request")
                write({"id": request_id, "result": result})
            except _OutputClosedError:
                break
            except (KeyError, OSError, RuntimeError, TypeError, ValueError) as exc:
                try:
                    error(request_id, exc)
                except _OutputClosedError:
                    break
    finally:
        if prompt_thread is not None and prompt_thread.is_alive():
            prompt_thread.join(timeout=_PROMPT_JOIN_TIMEOUT_SECONDS)
        try:
            if key is not None:
                close_owned(key)
        except (OarHostError, OSError):
            # Closing the owner socket releases the session even if the host
            # can no longer acknowledge the explicit close.
            pass
        finally:
            if prompt_thread is not None and prompt_thread.is_alive():
                prompt_thread.join(timeout=0.5)
            status_reader.shutdown(wait=True)
            client.close_transport()


if __name__ == "__main__":
    if hasattr(sys.stdin, "reconfigure") and hasattr(sys.stdout, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8")
        sys.stdout.reconfigure(encoding="utf-8")
    serve(OarSessionClient(), sys.stdin, sys.stdout)
