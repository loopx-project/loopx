"""Thin persistent Keep-Alive Python client for LoopX's TS OarSessionHost daemon.

Phase 1 foundation of the LoopX x OAR (@botiverse/oar@0.142.0) deep fusion:
- Launches and connects to the standalone Node 24 ``oar_session_host_server.ts``
  daemon over loopback NDJSON/TCP with persistent Keep-Alive connections.
- Keeps Python thin (~270 LOC): session lifecycle, OAR runtime probing,
  ``serveMcpTools`` Control Plane MCP, and OAR RecordEnvelope observation live
  in TypeScript alongside ``loopx/control_plane/**/*.ts``.
- Controlled via ``LOOPX_EXECUTION_ENGINE=oar`` during phased rollout.
"""
from __future__ import annotations

import atexit
import errno
import hashlib
import json
import os
import secrets
import select
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

from ..control_plane.runtime.node_probe import (
    MINIMUM_NODE_VERSION_TEXT,
    NodeProbe,
    node_typescript_flags,
    probe_node,
)
from ..control_plane.runtime.private_permissions import (
    protect_private_path,
    require_private_path,
)
from ..file_lock import exclusive_file_lock

OAR_HOST_INFO_SCHEMA = "loopx_oar_session_host_info_v0"
OAR_EXECUTION_ENGINE_ENV = "LOOPX_EXECUTION_ENGINE"
DEFAULT_RPC_TIMEOUT_SECONDS = 30.0
STARTUP_WAIT_SECONDS = 15.0
_MAX_RESPONSE_BYTES = 16 * 1024 * 1024


class OarHostError(RuntimeError):
    """Typed error returned by the LoopX OAR Session Host."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class OarHostEndpoint:
    host: str
    port: int
    auth_nonce: str
    pid: int
    fingerprint: str
    info_path: Path


def oar_execution_engine_selected(environ: dict[str, str] | None = None) -> bool:
    env = os.environ if environ is None else environ
    return env.get(OAR_EXECUTION_ENGINE_ENV, "").strip().lower() == "oar"


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _server_entrypoint() -> Path:
    return _repo_root() / "loopx" / "control_plane" / "oar" / "session_host_server.ts"


def oar_package_manifest_path() -> Path:
    """Match Node's preference for the wheel's adjacent dependency bundle."""
    embedded = _server_entrypoint().parent / "node_modules" / "@botiverse" / "oar" / "package.json"
    return embedded if embedded.is_file() else _repo_root() / "node_modules" / "@botiverse" / "oar" / "package.json"


def _source_fingerprint() -> str:
    root = _repo_root()
    control_plane_dir = root / "loopx" / "control_plane"
    digest = hashlib.sha256()
    digest.update(b"loopx_oar_host_fingerprint_v1\0")
    digest.update(os.fsencode(os.path.normcase(os.fspath(root.resolve()))))
    digest.update(b"\0")
    sources = []
    for directory, subdirectories, filenames in os.walk(control_plane_dir):
        subdirectories[:] = [name for name in subdirectories if name != "node_modules"]
        sources.extend(Path(directory) / name for name in filenames if name.endswith(".ts"))
    for path in sorted(sources):
        rel = path.relative_to(root).as_posix()
        digest.update(rel.encode("utf-8"))
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    for manifest in ("package.json", "package-lock.json"):
        manifest_path = root / manifest
        if manifest_path.is_file():
            digest.update(manifest.encode("utf-8"))
            digest.update(b"\0")
            digest.update(manifest_path.read_bytes())
            digest.update(b"\0")
    for path in (_server_entrypoint().parent / "npm-runtime-manifest.json", oar_package_manifest_path()):
        if path.is_file():
            digest.update(path.relative_to(root).as_posix().encode("utf-8"))
            digest.update(b"\0")
            digest.update(path.read_bytes())
            digest.update(b"\0")
    return digest.hexdigest()


def _default_runtime_dir() -> Path:
    override = os.environ.get("LOOPX_OAR_HOST_DIR", "").strip()
    if override:
        return Path(override)
    uid = getattr(os, "getuid", lambda: 0)()
    return Path(tempfile.gettempdir()) / f"loopx-oar-host-{uid}"


def _ensure_private_runtime_dir(runtime_dir: Path) -> None:
    try:
        runtime_dir.lstat()
        existed = True
    except FileNotFoundError:
        existed = False
    except OSError as exc:
        raise OarHostError(
            "oar_runtime_dir_untrusted",
            f"Cannot inspect OAR runtime directory: {exc}",
        ) from exc
    if not existed:
        try:
            runtime_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
            protect_private_path(runtime_dir, directory=True)
        except OSError as exc:
            raise OarHostError(
                "oar_runtime_dir_untrusted",
                f"Cannot create private OAR runtime directory: {exc}",
            ) from exc
    try:
        require_private_path(runtime_dir, directory=True)
    except OSError as exc:
        raise OarHostError(
            "oar_runtime_dir_untrusted",
            f"OAR runtime directory failed private ownership/permission check: {exc}",
        ) from exc


def _read_locator(info_path: Path, expected_fingerprint: str) -> OarHostEndpoint | None:
    try:
        require_private_path(info_path.parent, directory=True)
    except OSError as exc:
        raise OarHostError(
            "oar_runtime_dir_untrusted",
            f"OAR runtime directory failed private ownership/permission check: {exc}",
        ) from exc
    try:
        descriptor = os.open(info_path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except FileNotFoundError:
        return None
    except OSError as exc:
        if exc.errno in {errno.ELOOP, errno.EACCES, errno.EPERM}:
            raise OarHostError(
                "oar_locator_untrusted",
                f"OAR locator path failed private ownership/symlink check: {exc}",
            ) from exc
        return None
    try:
        with os.fdopen(descriptor, "rb") as handle:
            if sys.platform != "win32":
                require_private_path(info_path, descriptor=handle.fileno())
            else:
                st = info_path.lstat()
                if (
                    stat.S_ISLNK(st.st_mode)
                    or getattr(st, "st_file_attributes", 0) & 0x400
                    or not stat.S_ISREG(st.st_mode)
                ):
                    raise OSError("locator is not a regular file")
            raw_text = handle.read().decode("utf-8")
    except OSError as exc:
        raise OarHostError(
            "oar_locator_untrusted",
            f"OAR locator failed private ownership/permission check: {exc}",
        ) from exc
    except UnicodeError:
        return None
    try:
        raw = json.loads(raw_text)
    except json.JSONDecodeError:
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


class OarSessionClient:
    """Thread-safe persistent Keep-Alive client for ``oar_session_host_server.ts``."""

    def __init__(
        self,
        *,
        runtime_dir: Path | None = None,
        idle_ms: int | None = None,
        timeout_seconds: float = DEFAULT_RPC_TIMEOUT_SECONDS,
    ) -> None:
        self._runtime_dir = runtime_dir or _default_runtime_dir()
        self._idle_ms = idle_ms
        self._timeout = timeout_seconds
        self._endpoint_lock = threading.Lock()
        self._lock = threading.Lock()
        self._control_lock = threading.Lock()
        self._endpoint: OarHostEndpoint | None = None
        self._sock: socket.socket | None = None
        self._buf = bytearray()
        self._control_sock: socket.socket | None = None
        self._control_buf = bytearray()
        atexit.register(self.close_transport)

    def close_transport(self) -> None:
        with self._lock:
            _close_quietly(self._sock)
            self._sock = None
            self._buf.clear()
        with self._control_lock:
            _close_quietly(self._control_sock)
            self._control_sock = None
            self._control_buf.clear()

    def _get_or_start_endpoint(self, *, force_refresh: bool = False) -> OarHostEndpoint:
        with self._endpoint_lock:
            if not force_refresh and self._endpoint is not None:
                return self._endpoint
            endpoint = self._ensure_daemon()
            self._endpoint = endpoint
            return endpoint

    def _ensure_daemon(self) -> OarHostEndpoint:
        fingerprint = _source_fingerprint()
        _ensure_private_runtime_dir(self._runtime_dir)
        info_path = self._runtime_dir / f"oar-host-{fingerprint[:16]}.json"

        existing = _read_locator(info_path, fingerprint)
        if existing is not None:
            try:
                self._ping_endpoint(existing)
                return existing
            except OSError:
                pass

        startup_lock_target = info_path.with_name(f"{info_path.name}.startup")
        with exclusive_file_lock(
            startup_lock_target,
            timeout_seconds=STARTUP_WAIT_SECONDS + 5.0,
            operation="oar_host_startup",
        ):
            # Re-verify inside the cross-process startup lock so concurrent
            # clients reuse the daemon started by whichever client won first.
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
                )

            auth_nonce = secrets.token_hex(24)
            env = dict(os.environ)
            env["LOOPX_OAR_HOST_TOKEN"] = auth_nonce
            if self._idle_ms is not None:
                env["LOOPX_OAR_HOST_IDLE_MS"] = str(self._idle_ms)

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
                    )
                endpoint = _read_locator(info_path, fingerprint)
                if endpoint is not None and endpoint.auth_nonce == auth_nonce:
                    try:
                        self._ping_endpoint(endpoint)
                    except OSError:
                        time.sleep(0.025)
                        continue
                    if proc.stderr is not None:
                        proc.stderr.close()
                    return endpoint
                time.sleep(0.025)

            proc.kill()
            raise OarHostError("oar_host_startup_timeout", "Timed out waiting for OAR Session Host locator")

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
            chunks = bytearray()
            while b"\n" not in chunks:
                part = conn.recv(4096)
                if not part:
                    break
                chunks.extend(part)
                if len(chunks) > 65536:
                    raise OSError("health response too large")
            if not chunks:
                raise OSError("empty health response")
            decoded = json.loads(bytes(chunks.split(b"\n", 1)[0]).decode("utf-8"))
            if not isinstance(decoded, dict) or decoded.get("ok") is not True:
                raise OSError("unhealthy OAR Session Host response")

    @staticmethod
    def _read_line_from(sock: socket.socket, buf: bytearray) -> bytes:
        while True:
            nl = buf.find(b"\n")
            if nl >= 0:
                line = bytes(buf[:nl])
                del buf[: nl + 1]
                return line
            chunk = sock.recv(65536)
            if not chunk:
                raise OSError("OAR Session Host closed connection")
            buf.extend(chunk)
            if len(buf) > _MAX_RESPONSE_BYTES:
                raise OarHostError("response_too_large", "OAR Session Host response exceeded byte limit")

    def _exchange(
        self,
        method: str,
        params: dict[str, object] | None,
        *,
        timeout: float | None,
        control_channel: bool,
    ) -> dict[str, object]:
        req_timeout = self._timeout if timeout is None else timeout
        keep_alive = method != "oar.shutdown"
        lock = self._control_lock if control_channel else self._lock
        endpoint = self._get_or_start_endpoint()

        with lock:
            sock = self._control_sock if control_channel else self._sock
            buf = self._control_buf if control_channel else self._buf

            if sock is not None and not _socket_alive(sock):
                _close_quietly(sock)
                sock = None
                buf.clear()

            if sock is None:
                try:
                    sock = socket.create_connection((endpoint.host, endpoint.port), timeout=req_timeout)
                except OSError:
                    endpoint = self._get_or_start_endpoint(force_refresh=True)
                    sock = socket.create_connection((endpoint.host, endpoint.port), timeout=req_timeout)
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                buf.clear()
                if control_channel:
                    self._control_sock = sock
                else:
                    self._sock = sock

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
                line = self._read_line_from(sock, buf)
            except Exception:
                _close_quietly(sock)
                buf.clear()
                if control_channel:
                    self._control_sock = None
                else:
                    self._sock = None
                if method == "oar.shutdown":
                    with self._endpoint_lock:
                        self._endpoint = None
                raise

            if not keep_alive:
                _close_quietly(sock)
                buf.clear()
                if control_channel:
                    self._control_sock = None
                else:
                    self._sock = None

        if method == "oar.shutdown":
            with self._control_lock:
                _close_quietly(self._control_sock)
                self._control_sock = None
                self._control_buf.clear()
            with self._endpoint_lock:
                self._endpoint = None

        decoded = json.loads(line.decode("utf-8"))
        if not isinstance(decoded, dict):
            raise OarHostError("invalid_response", "OAR Session Host returned non-object frame")
        if decoded.get("ok") is not True:
            raw_err = decoded.get("error")
            err: dict[str, object] = raw_err if isinstance(raw_err, dict) else {}
            raise OarHostError(
                str(err.get("code") or "oar_host_error"),
                str(err.get("message") or "OAR Session Host request failed"),
            )
        result = decoded.get("result")
        if not isinstance(result, dict):
            raise OarHostError("invalid_response", "OAR Session Host returned non-object result")
        return result

    def call(
        self,
        method: str,
        params: dict[str, object] | None = None,
        *,
        timeout: float | None = None,
    ) -> dict[str, object]:
        return self._exchange(method, params, timeout=timeout, control_channel=False)

    def _call_control(
        self,
        method: str,
        params: dict[str, object] | None = None,
        *,
        timeout: float | None = None,
    ) -> dict[str, object]:
        """Send live control RPCs on a dedicated socket independent of in-flight prompts."""
        return self._exchange(method, params, timeout=timeout, control_channel=True)

    def health(self) -> dict[str, object]:
        return self._call_control("oar.health")

    def probe_runtime(
        self,
        runtime_id: str,
        *,
        cwd: str | None = None,
        include_models: bool = False,
    ) -> dict[str, object]:
        params: dict[str, object] = {"runtime_id": runtime_id, "include_models": include_models}
        if cwd is not None:
            params["cwd"] = cwd
        return self.call("oar.probe_runtime", params)

    def open_session(self, params: dict[str, object]) -> dict[str, object]:
        return self.call("oar.open_session", params)

    def prompt(self, params: dict[str, object], *, timeout: float | None = None) -> dict[str, object]:
        return self.call("oar.prompt", params, timeout=timeout)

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
        return self._call_control("oar.steer_or_queue", params)

    def abort(self, session_key: str) -> dict[str, object]:
        return self._call_control("oar.abort", {"session_key": session_key})

    def answer_question(
        self,
        session_key: str,
        request_id: str,
        answer: dict[str, object],
    ) -> dict[str, object]:
        return self._call_control(
            "oar.answer_question",
            {
                "session_key": session_key,
                "request_id": request_id,
                "answer": answer,
            },
        )

    def read_records(
        self,
        session_key: str,
        *,
        after_seq: int = -1,
        limit: int = 500,
        include_view: bool = False,
    ) -> dict[str, object]:
        return self._call_control(
            "oar.read_records",
            {
                "session_key": session_key,
                "after_seq": after_seq,
                "limit": limit,
                "include_view": include_view,
            },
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
        return self._call_control("oar.sync_goal", params)

    def close_session(self, session_key: str) -> dict[str, object]:
        return self._call_control("oar.close_session", {"session_key": session_key})

    def shutdown(self) -> dict[str, object]:
        return self._call_control("oar.shutdown")


def collect_oar_runtime_readiness() -> dict[str, object]:
    """Non-throwing readiness summary for ``loopx doctor`` and diagnostics."""
    probe = probe_node()
    pkg_path = oar_package_manifest_path()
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
