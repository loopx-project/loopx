"""Thin persistent Keep-Alive Python client for LoopX's TS OarSessionHost daemon.

Deep fusion of LoopX x OAR (@botiverse/oar@0.142.0):
- Launches and reuses the standalone Node 24 ``session_host_server.ts`` daemon
  over loopback NDJSON/TCP with persistent Keep-Alive connections.
- Supports both unary RPCs and live NDJSON streaming RPCs (``prompt_stream``)
  plus complete OAR session controls (``deliver``, ``steer_or_queue``,
  ``withdraw``, ``abort``, ``stop_task``, ``compact``, ``answer_question``,
  ``sync_goal``, ``session_telemetry``, ``read_records``).
- Exposes a process-wide shared ``default_oar_client()`` singleton and
  ``collect_oar_runtime_readiness()`` for ``loopx doctor``.
"""
from __future__ import annotations

import atexit
from collections.abc import Callable
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import secrets
import select
import socket
import subprocess
import tempfile
import threading
import time
import uuid

from ..control_plane.runtime.node_probe import (
    MINIMUM_NODE_VERSION_TEXT,
    NodeProbe,
    node_typescript_flags,
    probe_node,
)

OAR_HOST_INFO_SCHEMA = "loopx_oar_session_host_info_v0"
OAR_EXECUTION_ENGINE_ENV = "LOOPX_EXECUTION_ENGINE"
DEFAULT_RPC_TIMEOUT_SECONDS = 30.0
STARTUP_WAIT_SECONDS = 15.0
_MAX_RESPONSE_BYTES = 16 * 1024 * 1024

StreamEventCallback = Callable[[dict[str, object]], None]


class OarHostError(RuntimeError):
    """Typed error returned by the LoopX OAR Session Host."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        failure_kind: str | None = None,
        recovery_kind: str | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.failure_kind = failure_kind
        self.recovery_kind = recovery_kind


@dataclass(frozen=True)
class OarHostEndpoint:
    host: str
    port: int
    auth_nonce: str
    pid: int
    fingerprint: str
    info_path: Path


def oar_execution_engine_selected(environ: dict[str, str] | None = None) -> bool:
    """Return True unless explicitly opted out via ``LOOPX_EXECUTION_ENGINE=legacy``."""
    env = os.environ if environ is None else environ
    raw = env.get(OAR_EXECUTION_ENGINE_ENV, "").strip().lower()
    if not raw:
        return True
    return raw == "oar"


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _server_entrypoint() -> Path:
    return _repo_root() / "loopx" / "control_plane" / "oar" / "session_host_server.ts"


def _source_fingerprint() -> str:
    oar_dir = _repo_root() / "loopx" / "control_plane" / "oar"
    digest = hashlib.sha256()
    for path in sorted(oar_dir.glob("*.ts")):
        digest.update(path.name.encode("utf-8"))
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    pkg = _repo_root() / "package.json"
    if pkg.is_file():
        digest.update(pkg.read_bytes())
    return digest.hexdigest()


def _default_runtime_dir() -> Path:
    override = os.environ.get("LOOPX_OAR_HOST_DIR", "").strip()
    if override:
        return Path(override)
    uid = getattr(os, "getuid", lambda: 0)()
    return Path(tempfile.gettempdir()) / f"loopx-oar-host-{uid}"


def _read_locator(info_path: Path, expected_fingerprint: str) -> OarHostEndpoint | None:
    if not info_path.is_file():
        return None
    try:
        raw = json.loads(info_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(raw, dict):
        return None
    if (
        raw.get("schema_version") != OAR_HOST_INFO_SCHEMA
        or raw.get("fingerprint") != expected_fingerprint
        or not isinstance(raw.get("host"), str)
        or not isinstance(raw.get("port"), int)
        or not isinstance(raw.get("token"), str)
        or not isinstance(raw.get("pid"), int)
    ):
        return None
    return OarHostEndpoint(
        host=raw["host"],
        port=raw["port"],
        auth_nonce=raw["token"],
        pid=raw["pid"],
        fingerprint=expected_fingerprint,
        info_path=info_path,
    )


def _socket_alive(sock: socket.socket) -> bool:
    try:
        readable, _, errored = select.select([sock], [], [sock], 0.0)
        return not readable and not errored
    except (OSError, ValueError):
        return False


def _close_quietly(sock: socket.socket | None) -> None:
    if sock is None:
        return
    try:
        sock.close()
    except OSError:
        pass


def _decode_error(decoded: dict[str, object]) -> OarHostError:
    raw_err = decoded.get("error")
    err: dict[str, object] = raw_err if isinstance(raw_err, dict) else {}
    code = str(err.get("code") or "oar_host_error")
    message = str(err.get("message") or "OAR Session Host request failed")
    failure_kind: str | None = None
    if code in {"oar_session_not_found", "oar_resume_cwd_mismatch"}:
        failure_kind = "session_missing"
    elif code in {"oar_unsupported_session_option", "oar_model_confirmation_failed", "invalid_request"}:
        failure_kind = "contract_rejected"
    elif code in {"oar_runtime_unavailable", "oar_dsh_output_token_limit_unsupported"}:
        failure_kind = "contract_rejected"
    return OarHostError(code, message, failure_kind=failure_kind)


class OarSessionClient:
    """Thread-safe persistent Keep-Alive client for ``session_host_server.ts``."""

    def __init__(
        self,
        *,
        runtime_dir: Path | None = None,
        idle_ms: int | None = None,
        timeout_seconds: float = DEFAULT_RPC_TIMEOUT_SECONDS,
        allow_scripted_runtime: bool = False,
    ) -> None:
        self._runtime_dir = runtime_dir or _default_runtime_dir()
        self._idle_ms = idle_ms
        self._timeout = timeout_seconds
        self._allow_scripted_runtime = allow_scripted_runtime
        self._lock = threading.Lock()
        self._endpoint: OarHostEndpoint | None = None
        self._sock: socket.socket | None = None
        self._buf = bytearray()
        atexit.register(self.close_transport)

    def close_transport(self) -> None:
        with self._lock:
            _close_quietly(self._sock)
            self._sock = None
            self._buf.clear()

    def _ensure_daemon(self) -> OarHostEndpoint:
        fingerprint = _source_fingerprint()
        self._runtime_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        suffix = "-scripted" if self._allow_scripted_runtime else ""
        info_path = self._runtime_dir / f"oar-host-{fingerprint[:16]}{suffix}.json"

        existing = _read_locator(info_path, fingerprint)
        if existing is not None:
            try:
                self._ping_endpoint(existing)
                return existing
            except OSError:
                pass

        probe: NodeProbe = probe_node()
        if not probe.ready or not probe.executable:
            raise OarHostError(
                probe.diagnostic_code or "node_unavailable",
                probe.failure_message,
                failure_kind="contract_rejected",
            )

        auth_nonce = secrets.token_hex(24)
        env = dict(os.environ)
        env["LOOPX_OAR_HOST_TOKEN"] = auth_nonce
        if self._idle_ms is not None:
            env["LOOPX_OAR_HOST_IDLE_MS"] = str(self._idle_ms)
        if self._allow_scripted_runtime:
            env["LOOPX_OAR_ALLOW_SCRIPTED_RUNTIME"] = "1"

        cmd = [
            probe.executable,
            "--no-warnings",
            "--experimental-sqlite",
            "--experimental-strip-types",
            *node_typescript_flags(),
            str(_server_entrypoint()),
            "--info",
            str(info_path),
            "--fingerprint",
            fingerprint,
        ]
        proc = subprocess.Popen(
            cmd,
            cwd=str(_repo_root()),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )

        deadline = time.monotonic() + STARTUP_WAIT_SECONDS
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                stderr_text = ""
                if proc.stderr is not None:
                    stderr_text = proc.stderr.read().decode("utf-8", errors="replace").strip()
                raise OarHostError(
                    "oar_host_startup_failed",
                    f"OAR Session Host exited during startup (code={proc.returncode}): {stderr_text[:300]}",
                    failure_kind="transport_lost",
                )
            endpoint = _read_locator(info_path, fingerprint)
            if endpoint is not None and endpoint.auth_nonce == auth_nonce:
                if proc.stderr is not None:
                    proc.stderr.close()
                return endpoint
            time.sleep(0.025)

        proc.kill()
        raise OarHostError(
            "oar_host_startup_timeout",
            "Timed out waiting for OAR Session Host locator",
            failure_kind="executor_timeout",
        )

    def _ping_endpoint(self, endpoint: OarHostEndpoint) -> None:
        with socket.create_connection((endpoint.host, endpoint.port), timeout=2.0) as conn:
            conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            frame = json.dumps({
                "request_id": uuid.uuid4().hex,
                "token": endpoint.auth_nonce,
                "method": "oar.health",
                "params": {},
                "keep_alive": False,
            }) + "\n"
            conn.sendall(frame.encode("utf-8"))
            data = conn.recv(4096)
            if not data:
                raise OSError("empty health response")

    def _read_line_locked(self, sock: socket.socket) -> bytes:
        while True:
            nl = self._buf.find(b"\n")
            if nl >= 0:
                line = bytes(self._buf[:nl])
                del self._buf[: nl + 1]
                return line
            chunk = sock.recv(65536)
            if not chunk:
                raise OSError("OAR Session Host closed connection")
            self._buf.extend(chunk)
            if len(self._buf) > _MAX_RESPONSE_BYTES:
                raise OarHostError(
                    "response_too_large",
                    "OAR Session Host response exceeded byte limit",
                    failure_kind="transport_lost",
                )

    def _open_dedicated_socket(self, timeout: float) -> tuple[OarHostEndpoint, socket.socket]:
        with self._lock:
            if self._endpoint is None:
                self._endpoint = self._ensure_daemon()
            endpoint = self._endpoint
        try:
            sock = socket.create_connection((endpoint.host, endpoint.port), timeout=timeout)
        except OSError:
            with self._lock:
                endpoint = self._ensure_daemon()
                self._endpoint = endpoint
            sock = socket.create_connection((endpoint.host, endpoint.port), timeout=timeout)
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        sock.settimeout(timeout)
        return endpoint, sock

    def call(
        self,
        method: str,
        params: dict[str, object] | None = None,
        *,
        timeout: float | None = None,
    ) -> dict[str, object]:
        req_timeout = self._timeout if timeout is None else timeout
        keep_alive = method != "oar.shutdown"
        with self._lock:
            if self._endpoint is None:
                self._endpoint = self._ensure_daemon()
            endpoint = self._endpoint

            if self._sock is not None and not _socket_alive(self._sock):
                _close_quietly(self._sock)
                self._sock = None
                self._buf.clear()

            if self._sock is None:
                try:
                    sock = socket.create_connection((endpoint.host, endpoint.port), timeout=req_timeout)
                except OSError:
                    endpoint = self._ensure_daemon()
                    self._endpoint = endpoint
                    sock = socket.create_connection((endpoint.host, endpoint.port), timeout=req_timeout)
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                self._sock = sock
                self._buf.clear()

            sock = self._sock
            sock.settimeout(req_timeout)
            payload = {
                "request_id": uuid.uuid4().hex,
                "token": endpoint.auth_nonce,
                "method": method,
                "params": params or {},
                "keep_alive": keep_alive,
            }
            wire = (json.dumps(payload, separators=(",", ":")) + "\n").encode("utf-8")
            try:
                sock.sendall(wire)
                line = self._read_line_locked(sock)
            except Exception:
                _close_quietly(self._sock)
                self._sock = None
                self._buf.clear()
                if method == "oar.shutdown":
                    self._endpoint = None
                raise

            if not keep_alive:
                _close_quietly(self._sock)
                self._sock = None
                self._buf.clear()
                self._endpoint = None

        decoded = json.loads(line.decode("utf-8"))
        if not isinstance(decoded, dict):
            raise OarHostError("invalid_response", "OAR Session Host returned non-object frame")
        if decoded.get("ok") is not True:
            raise _decode_error(decoded)
        result = decoded.get("result")
        if not isinstance(result, dict):
            raise OarHostError("invalid_response", "OAR Session Host returned non-object result")
        return result

    def prompt_stream(
        self,
        params: dict[str, object],
        *,
        on_event: StreamEventCallback | None = None,
        timeout: float | None = None,
    ) -> dict[str, object]:
        """Run ``oar.prompt_stream`` on a dedicated connection so concurrent ``abort``
        calls on the shared Keep-Alive transport never block behind an active turn.
        """
        req_timeout = self._timeout if timeout is None else timeout
        endpoint, sock = self._open_dedicated_socket(req_timeout)
        buf = bytearray()
        payload = {
            "request_id": uuid.uuid4().hex,
            "token": endpoint.auth_nonce,
            "method": "oar.prompt_stream",
            "params": params,
            "keep_alive": False,
        }
        wire = (json.dumps(payload, separators=(",", ":")) + "\n").encode("utf-8")
        try:
            sock.sendall(wire)
            while True:
                nl = buf.find(b"\n")
                while nl < 0:
                    chunk = sock.recv(65536)
                    if not chunk:
                        raise OarHostError(
                            "oar_stream_closed",
                            "OAR Session Host closed stream before turn finished",
                            failure_kind="transport_lost",
                        )
                    buf.extend(chunk)
                    if len(buf) > _MAX_RESPONSE_BYTES:
                        raise OarHostError(
                            "response_too_large",
                            "OAR Session Host stream exceeded byte limit",
                            failure_kind="transport_lost",
                        )
                    nl = buf.find(b"\n")
                raw_line = bytes(buf[:nl])
                del buf[: nl + 1]
                decoded = json.loads(raw_line.decode("utf-8"))
                if not isinstance(decoded, dict):
                    raise OarHostError("invalid_response", "OAR Session Host returned non-object frame")
                if decoded.get("stream") is True:
                    event = decoded.get("event")
                    if on_event is not None and isinstance(event, dict):
                        on_event(event)
                    continue
                if decoded.get("ok") is not True:
                    raise _decode_error(decoded)
                result = decoded.get("result")
                if not isinstance(result, dict):
                    raise OarHostError("invalid_response", "OAR Session Host returned non-object result")
                return result
        except socket.timeout as exc:
            raise OarHostError(
                "oar_prompt_timeout",
                "OAR prompt timed out waiting for turn completion",
                failure_kind="executor_timeout",
            ) from exc
        finally:
            _close_quietly(sock)

    def health(self) -> dict[str, object]:
        return self.call("oar.health")

    def list_runtimes(self) -> dict[str, object]:
        return self.call("oar.list_runtimes")

    def list_sessions(self) -> dict[str, object]:
        return self.call("oar.list_sessions")

    def probe_runtime(
        self,
        runtime_id: str,
        *,
        cwd: str | None = None,
        include_models: bool = False,
        executable_path: str | None = None,
    ) -> dict[str, object]:
        params: dict[str, object] = {"runtime_id": runtime_id, "include_models": include_models}
        if cwd is not None:
            params["cwd"] = cwd
        if executable_path is not None:
            params["executable_path"] = executable_path
        return self.call("oar.probe_runtime", params)

    def probe_all_runtimes(
        self,
        *,
        runtime_ids: list[str] | None = None,
        cwd: str | None = None,
        include_models: bool = False,
        timeout: float | None = 60.0,
    ) -> dict[str, object]:
        params: dict[str, object] = {"include_models": include_models}
        if runtime_ids is not None:
            params["runtime_ids"] = runtime_ids
        if cwd is not None:
            params["cwd"] = cwd
        return self.call("oar.probe_all_runtimes", params, timeout=timeout)

    def open_session(self, params: dict[str, object], *, timeout: float | None = 65.0) -> dict[str, object]:
        return self.call("oar.open_session", params, timeout=timeout)

    def prompt(self, params: dict[str, object], *, timeout: float | None = None) -> dict[str, object]:
        return self.call("oar.prompt", params, timeout=timeout)

    def deliver(
        self,
        session_key: str,
        text: str,
        *,
        input_id: str | None = None,
        when: str | None = None,
    ) -> dict[str, object]:
        params: dict[str, object] = {"session_key": session_key, "input": text}
        if input_id is not None:
            params["input_id"] = input_id
        if when is not None:
            params["when"] = when
        return self.call("oar.deliver", params)

    def steer_or_queue(
        self,
        session_key: str,
        text: str,
        *,
        input_id: str | None = None,
    ) -> dict[str, object]:
        params: dict[str, object] = {"session_key": session_key, "input": text}
        if input_id is not None:
            params["input_id"] = input_id
        return self.call("oar.steer_or_queue", params)

    def withdraw(self, session_key: str, input_id: str) -> dict[str, object]:
        return self.call("oar.withdraw", {"session_key": session_key, "input_id": input_id})

    def abort(self, session_key: str) -> dict[str, object]:
        return self.call("oar.abort", {"session_key": session_key})

    def stop_task(self, session_key: str, task_id: str) -> dict[str, object]:
        return self.call("oar.stop_task", {"session_key": session_key, "task_id": task_id})

    def compact(self, session_key: str, *, timeout_ms: int | None = None) -> dict[str, object]:
        params: dict[str, object] = {"session_key": session_key}
        if timeout_ms is not None:
            params["timeout_ms"] = timeout_ms
        return self.call("oar.compact", params, timeout=60.0)

    def answer_question(
        self,
        session_key: str,
        request_id: str,
        answer: dict[str, object],
    ) -> dict[str, object]:
        return self.call(
            "oar.answer_question",
            {"session_key": session_key, "request_id": request_id, "answer": answer},
        )

    def sync_goal(
        self,
        session_key: str,
        objective: str,
        *,
        status: str | None = None,
        token_budget: int | None = None,
    ) -> dict[str, object]:
        params: dict[str, object] = {"session_key": session_key, "objective": objective}
        if status is not None:
            params["status"] = status
        if token_budget is not None:
            params["token_budget"] = token_budget
        return self.call("oar.sync_goal", params)

    def session_telemetry(self, session_key: str) -> dict[str, object]:
        return self.call("oar.session_telemetry", {"session_key": session_key})

    def read_records(
        self,
        session_key: str,
        *,
        after_seq: int = -1,
        limit: int = 500,
        include_view: bool = False,
        include_conversation: bool = False,
        include_tasks: bool = False,
    ) -> dict[str, object]:
        return self.call(
            "oar.read_records",
            {
                "session_key": session_key,
                "after_seq": after_seq,
                "limit": limit,
                "include_view": include_view,
                "include_conversation": include_conversation,
                "include_tasks": include_tasks,
            },
        )

    def close_session(self, session_key: str) -> dict[str, object]:
        return self.call("oar.close_session", {"session_key": session_key})

    def shutdown(self) -> dict[str, object]:
        return self.call("oar.shutdown")


_DEFAULT_CLIENT_LOCK = threading.Lock()
_DEFAULT_CLIENT: OarSessionClient | None = None


def default_oar_client() -> OarSessionClient:
    """Return the process-wide persistent Keep-Alive OAR client."""
    global _DEFAULT_CLIENT
    with _DEFAULT_CLIENT_LOCK:
        if _DEFAULT_CLIENT is None:
            _DEFAULT_CLIENT = OarSessionClient()
        return _DEFAULT_CLIENT


def collect_oar_runtime_readiness() -> dict[str, object]:
    """Non-throwing readiness summary for ``loopx doctor`` and diagnostics."""
    probe = probe_node()
    pkg_path = _repo_root() / "node_modules" / "@botiverse" / "oar" / "package.json"
    oar_version: str | None = None
    if pkg_path.is_file():
        try:
            oar_version = str(json.loads(pkg_path.read_text(encoding="utf-8")).get("version") or "") or None
        except (OSError, json.JSONDecodeError):
            oar_version = None
    ready = probe.ready and oar_version is not None
    return {
        "schema_version": "loopx_oar_readiness_v0",
        "ready": ready,
        "engine_selected": oar_execution_engine_selected(),
        "minimum_node_version": MINIMUM_NODE_VERSION_TEXT,
        "node_status": probe.status,
        "detected_node_version": probe.version,
        "oar_package_installed": oar_version is not None,
        "oar_version": oar_version,
    }
