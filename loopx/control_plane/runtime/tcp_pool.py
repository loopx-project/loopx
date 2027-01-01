"""Bounded keep-alive TCP connection pool for the local TypeScript Effect runtime.

Persistent connections avoid per-RPC loopback TCP handshakes and TIME_WAIT
churn across multi-crossing control-plane commands while strictly preserving
at-most-once ambiguity semantics: stale sockets are discarded only *before*
sending a request, never silently retried after ``sendall``.
"""

from __future__ import annotations

import atexit
import json
import math
import os
import select
import socket
import time
from collections import deque
from collections.abc import Callable, Mapping
from contextlib import suppress
from threading import Lock

from .effect_client_errors import EffectRuntimeHostPermissionError, EffectRuntimeResponseAmbiguous

MAX_RESPONSE_BYTES = 8 * 1024 * 1024


def encode_rpc_json(value: Mapping[str, object]) -> bytes:
    # Count and transmit UTF-8 bytes; lone surrogates retain valid JSON escapes.
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode(
        "utf-8", errors="backslashreplace",
    )


def source_number_tokens(value: object) -> list[list[object]]:
    """Carry numeric IO spellings that a JavaScript number cannot distinguish.

    This is transport metadata.
    Fractional doubles and safe integers keep their existing object transport.
    """
    tokens: list[list[object]] = []

    def visit(item: object, path: list[object]) -> None:
        if isinstance(item, float) and not math.isfinite(item):
            raise ValueError("Context source numbers must be finite")
        if (isinstance(item, float) and item.is_integer()
                or type(item) is int and abs(item) > 2**53 - 1):
            tokens.append([path, json.dumps(item, allow_nan=False)])
        elif isinstance(item, Mapping):
            for key, child in item.items():
                visit(child, [*path, key])
        elif isinstance(item, (list, tuple)):
            for index, child in enumerate(item):
                visit(child, [*path, index])

    visit(value, [])
    return tokens

_MAX_IDLE_PER_ENDPOINT = 8
_MAX_ENDPOINTS = 16
_DEFAULT_MAX_IDLE_AGE_SECONDS = 30.0
_MIN_SERVER_IDLE_MS_FOR_POOL = 2_000
_MAX_SERVER_IDLE_MS = 2**31 - 1  # Node timer limit enforced by effect_runtime_server.ts
_DEFAULT_CREATE_CONNECTION = socket.create_connection

_EndpointKey = tuple[str, int, str]
_pool_lock = Lock()
_idle_sockets: dict[_EndpointKey, deque[tuple[socket.socket, float]]] = {}


def _max_idle_age_seconds() -> float:
    raw = os.environ.get("LOOPX_EFFECT_RUNTIME_IDLE_MS")
    if raw is None:
        return _DEFAULT_MAX_IDLE_AGE_SECONDS
    # The server accepts ASCII decimals with any number of leading zeroes.
    # Bound significant digits before conversion, including on a warm daemon.
    digits = raw.lstrip("0")
    if not 1 <= len(digits) <= 10 or not digits.isascii() or not digits.isdecimal():
        return 0.0
    idle_ms = int(digits)
    if not _MIN_SERVER_IDLE_MS_FOR_POOL <= idle_ms <= _MAX_SERVER_IDLE_MS:
        return 0.0
    return min(_DEFAULT_MAX_IDLE_AGE_SECONDS, idle_ms / 4_000.0)


def tcp_keepalive_eligible(
    *,
    method: str,
    connect_fn: Callable[..., socket.socket],
) -> bool:
    """Return True when a loopback TCP RPC may opt into keep-alive pooling."""
    return (
        method != "runtime.shutdown"
        and connect_fn is _DEFAULT_CREATE_CONNECTION
        and _max_idle_age_seconds() > 0.0
    )


def _close_socket(sock: socket.socket) -> None:
    close = getattr(sock, "close", None)
    if close is not None:
        with suppress(OSError):
            close()


def _socket_looks_dead_before_send(sock: socket.socket) -> bool:
    """Detect peer-closed or dirty idle sockets before transmitting any byte."""
    try:
        readable, _, errored = select.select([sock], [], [sock], 0.0)
    except (OSError, ValueError):
        return True
    return bool(readable or errored)


def _checkout_socket(key: _EndpointKey, max_age: float) -> socket.socket | None:
    now = time.monotonic()
    discarded: list[socket.socket] = []
    chosen: socket.socket | None = None
    with _pool_lock:
        bucket = _idle_sockets.get(key)
        if bucket is not None:
            while bucket:
                sock, last_used = bucket.pop()
                if now - last_used > max_age or _socket_looks_dead_before_send(sock):
                    discarded.append(sock)
                    continue
                chosen = sock
                break
            if not bucket:
                _idle_sockets.pop(key, None)
    for sock in discarded:
        _close_socket(sock)
    return chosen


def _checkin_socket(key: _EndpointKey, sock: socket.socket) -> None:
    evicted: list[socket.socket] = []
    with _pool_lock:
        if key not in _idle_sockets and len(_idle_sockets) >= _MAX_ENDPOINTS:
            oldest_key = next(iter(_idle_sockets))
            old_bucket = _idle_sockets.pop(oldest_key)
            evicted.extend(old_sock for old_sock, _ts in old_bucket)
        bucket = _idle_sockets.setdefault(key, deque())
        while len(bucket) >= _MAX_IDLE_PER_ENDPOINT:
            old_sock, _ts = bucket.popleft()
            evicted.append(old_sock)
        bucket.append((sock, time.monotonic()))
    for old_sock in evicted:
        _close_socket(old_sock)


def close_pooled_endpoint(host: str, port: int, token: str | None = None) -> None:
    """Close all idle keep-alive sockets targeting one runtime host/port."""
    to_close: list[socket.socket] = []
    with _pool_lock:
        matching_keys = [
            key for key in _idle_sockets
            if key[0] == host and key[1] == port and (token is None or key[2] == token)
        ]
        for key in matching_keys:
            bucket = _idle_sockets.pop(key)
            to_close.extend(sock for sock, _ts in bucket)
    for sock in to_close:
        _close_socket(sock)


def close_all_pooled_connections() -> None:
    """Close every idle keep-alive socket held by this process."""
    with _pool_lock:
        buckets = list(_idle_sockets.values())
        _idle_sockets.clear()
    for bucket in buckets:
        for sock, _ts in bucket:
            _close_socket(sock)


def _reset_pool_after_fork() -> None:
    # Parent and child cannot share a response stream or a lock held by a
    # vanished parent thread. Close only the child's descriptor copies.
    global _pool_lock
    _pool_lock = Lock()
    close_all_pooled_connections()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_reset_pool_after_fork)
atexit.register(close_all_pooled_connections)


def _read_single_frame(
    sock: socket.socket, encoded: bytes, timeout: float, max_response_bytes: int,
    response_timeout: float | None = None,
) -> bytes:
    chunks: list[bytes] = []
    size = 0
    sock.settimeout(timeout)
    # sendall can fail after dispatch. From here a retry needs a receipt.
    sock.sendall(encoded)
    deadline = time.monotonic() + response_timeout if response_timeout is not None else None
    while True:
        if deadline is not None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("Effect runtime response timed out")
            sock.settimeout(remaining)
        chunk = sock.recv(64 * 1024)
        if not chunk:
            if deadline is not None:
                raise ConnectionError("Incomplete Effect runtime response")
            break
        chunks.append(chunk)
        size += len(chunk)
        if size > max_response_bytes:
            raise RuntimeError("TypeScript Effect runtime response is oversized")
        if b"\n" in chunk:
            break
    return b"".join(chunks)


def exchange_tcp_frame(
    info: Mapping[str, object],
    encoded: bytes,
    *,
    method: str,
    timeout: float,
    response_timeout: float | None = None,
) -> bytes:
    """Exchange one NDJSON frame. Only failures before send are retryable."""
    port_value = info["port"]
    if not isinstance(port_value, (int, str, bytes)):
        raise TypeError(f"invalid runtime port: {type(port_value).__name__}")
    host, port, token = str(info["host"]), int(port_value), str(info.get("token", ""))
    use_pool = tcp_keepalive_eligible(method=method, connect_fn=socket.create_connection)
    if method == "runtime.shutdown":
        close_pooled_endpoint(host, port)
    key = (host, port, token)
    max_age = _max_idle_age_seconds() if use_pool else 0.0
    sock = _checkout_socket(key, max_age) if max_age > 0 else None
    if sock is None:
        try:
            sock = socket.create_connection((host, port), timeout=timeout)
        except PermissionError as exc:
            raise EffectRuntimeHostPermissionError() from exc
        if max_age > 0 and socket.create_connection is _DEFAULT_CREATE_CONNECTION:
            with suppress(OSError):
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)

    reusable = False
    try:
        frame = _read_single_frame(sock, encoded, timeout, MAX_RESPONSE_BYTES, response_timeout)
        # Only reuse when the server kept the connection alive (unauthenticated
        # or malformed responses are closed by the server via socket.end).
        if (
            max_age > 0 and frame.endswith(b"\n")
            and frame.find(b"\n") == len(frame) - 1
            and b'"authentication_failed"' not in frame
            and b'"malformed_json"' not in frame
            and b'"request_too_large"' not in frame
        ):
            reusable = True
        return frame
    except (OSError, RuntimeError) as exc:
        raise EffectRuntimeResponseAmbiguous(method, timeout=response_timeout or timeout) from exc
    finally:
        if reusable:
            _checkin_socket(key, sock)
        else:
            _close_socket(sock)
