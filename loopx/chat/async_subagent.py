"""Thin Python orchestration & durable callbacks for LoopX async subagent sessions.

All planning, validation, depth/concurrency bounds, permission inheritance,
callback decisions, and list projection are owned by TypeScript
(`loopx/control_plane/collaboration/async_subagent.ts`).
This module only handles ChatSessionStore persistence, locking, non-blocking
turn dispatch, and fail-open callback delivery / restart recovery.
"""
from __future__ import annotations

from collections.abc import Mapping
import base64
from dataclasses import dataclass
import hashlib
import hmac
import json
import logging
import os
from pathlib import Path
import re
import secrets
import stat
import threading
import time
from typing import Any, Literal

from ..control_plane.effect_runtime import (
    EffectRuntimeRejected,
    effect_runtime_result,
)
from ..control_plane.runtime.time import chronology_key
from .endpoint_catalog import OAR_CHAT_RUNTIME_BY_AGENT_ID
from .store import (
    CHAT_SESSION_MODE_MANAGED,
    ChatSessionConflictError,
    TERMINAL_TURN_STATES,
    utc_now,
)

LOGGER = logging.getLogger(__name__)

SUBAGENT_TOKEN_HEADER = "X-LoopX-Subagent-Token"
SUBAGENT_SECRET_FILENAME = ".async-subagent-secret"
SUBAGENT_OWNER_TOKEN_MAX_TTL_SEC = 300
_B64URL_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_HEX_64_RE = re.compile(r"^[0-9a-f]{64}$")
_OPAQUE_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,159}$")
_SECRET_FILE_LOCK = threading.Lock()

_SPAWN_GLOBAL_LOCK = threading.Lock()
_SPAWN_PARENT_LOCKS: dict[str, tuple[threading.Lock, int]] = {}
_CALLBACK_LOCKS_GUARD = threading.Lock()
_CALLBACK_LOCKS: dict[str, tuple[threading.Lock, int]] = {}


@dataclass(frozen=True)
class SubagentCapability:
    """Verified HMAC-signed capability authorizing async subagent operations for one parent session."""

    scope: Literal["session", "owner"]
    parent_session_id: str
    goal_id: str | None
    workspace_root: Path | None


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(text: str) -> bytes:
    if not text or not _B64URL_RE.match(text):
        raise AsyncSubagentError(
            "Invalid subagent capability token encoding.",
            status_code=403,
            error_code="invalid_subagent_capability",
        )
    padding = "=" * (-len(text) % 4)
    try:
        return base64.urlsafe_b64decode((text + padding).encode("ascii"))
    except ValueError as exc:
        raise AsyncSubagentError(
            "Invalid subagent capability token encoding.",
            status_code=403,
            error_code="invalid_subagent_capability",
        ) from exc


def _load_or_create_subagent_secret(store_root: Path) -> bytes:
    """Load or atomically initialize the per-runtime 0600 HMAC secret for subagent capabilities."""
    root = store_root.expanduser().resolve()
    secret_path = root / SUBAGENT_SECRET_FILENAME
    with _SECRET_FILE_LOCK:
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
        if not secret_path.exists() and not secret_path.is_symlink():
            secret_hex = secrets.token_hex(32)
            tmp_path = root / f"{SUBAGENT_SECRET_FILENAME}.{secrets.token_hex(8)}.tmp"
            tmp_fd = os.open(
                tmp_path,
                os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0),
                0o600,
            )
            try:
                try:
                    os.write(tmp_fd, f"{secret_hex}\n".encode("ascii"))
                    os.fsync(tmp_fd)
                finally:
                    os.close(tmp_fd)
                try:
                    os.link(tmp_path, secret_path)
                except FileExistsError:
                    pass
                else:
                    try:
                        dir_fd = os.open(root, os.O_RDONLY)
                        try:
                            os.fsync(dir_fd)
                        finally:
                            os.close(dir_fd)
                    except OSError:
                        pass
            finally:
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    pass
        try:
            fd = os.open(secret_path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        except OSError as exc:
            raise AsyncSubagentError(
                "Subagent capability secret is unavailable.",
                status_code=500,
                error_code="subagent_auth_unavailable",
            ) from exc
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or (stat.S_IMODE(st.st_mode) & 0o077) != 0:
                raise AsyncSubagentError(
                    "Subagent capability secret permissions are unsafe.",
                    status_code=500,
                    error_code="subagent_auth_unavailable",
                )
            raw = os.read(fd, 128).decode("ascii", errors="strict").strip().lower()
        except (OSError, UnicodeDecodeError) as exc:
            raise AsyncSubagentError(
                "Subagent capability secret is unreadable.",
                status_code=500,
                error_code="subagent_auth_unavailable",
            ) from exc
        finally:
            os.close(fd)
        if not _HEX_64_RE.match(raw):
            raise AsyncSubagentError(
                "Subagent capability secret is corrupted.",
                status_code=500,
                error_code="subagent_auth_unavailable",
            )
        return bytes.fromhex(raw)


def issue_subagent_capability_token(
    *,
    store_root: Path,
    parent_session_id: str,
    goal_id: str | None,
    workspace_root: Path | str | None,
    scope: Literal["session", "owner"] = "session",
    ttl_sec: int | None = None,
) -> str:
    """Mint an HMAC-SHA256 capability token bound to one parent session and optional workspace root."""
    parent_sid = _require_opaque_session_id(parent_session_id, field="parent_session_id")
    if scope not in {"session", "owner"}:
        raise AsyncSubagentError("Unsupported capability scope.", status_code=400, error_code="invalid_request")
    ws_str: str | None = None
    if scope == "session":
        if workspace_root is None or not str(workspace_root).strip():
            raise AsyncSubagentError(
                "Session capability requires an authorized workspace root.",
                status_code=400,
                error_code="invalid_workspace_path",
            )
        ws_str = str(Path(workspace_root).expanduser().resolve())
    elif workspace_root is not None and str(workspace_root).strip():
        ws_str = str(Path(workspace_root).expanduser().resolve())
    now = int(time.time())
    payload: dict[str, Any] = {
        "gid": goal_id if isinstance(goal_id, str) and goal_id.strip() else None,
        "iat": now,
        "scope": scope,
        "sid": parent_sid,
        "v": 1,
        "ws": ws_str,
    }
    if scope == "owner":
        effective_ttl = 60 if ttl_sec is None else int(ttl_sec)
        if effective_ttl <= 0 or effective_ttl > SUBAGENT_OWNER_TOKEN_MAX_TTL_SEC:
            raise AsyncSubagentError("Owner capability TTL out of range.", status_code=400, error_code="invalid_request")
        payload["exp"] = now + effective_ttl
    elif ttl_sec is not None:
        if ttl_sec <= 0:
            raise AsyncSubagentError("Capability TTL must be positive.", status_code=400, error_code="invalid_request")
        payload["exp"] = now + int(ttl_sec)
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    payload_b64 = _b64url_encode(canonical)
    secret = _load_or_create_subagent_secret(store_root)
    sig_b64 = _b64url_encode(hmac.new(secret, payload_b64.encode("ascii"), hashlib.sha256).digest())
    return f"{payload_b64}.{sig_b64}"


def verify_subagent_capability_token(
    *,
    store_root: Path,
    token: str | None,
    expected_parent_session_id: str,
) -> SubagentCapability:
    """Strictly verify an HMAC-signed capability token against the target parent session."""
    if not isinstance(token, str) or not token.strip():
        raise AsyncSubagentError(
            "Subagent capability token required.",
            status_code=403,
            error_code="subagent_capability_required",
        )
    raw = token.strip()
    if len(raw) > 4096 or raw.count(".") != 1:
        raise AsyncSubagentError(
            "Invalid subagent capability token.",
            status_code=403,
            error_code="invalid_subagent_capability",
        )
    payload_b64, sig_b64 = raw.split(".", 1)
    if not _B64URL_RE.match(payload_b64) or not _B64URL_RE.match(sig_b64):
        raise AsyncSubagentError(
            "Invalid subagent capability token.",
            status_code=403,
            error_code="invalid_subagent_capability",
        )
    secret = _load_or_create_subagent_secret(store_root)
    expected_sig_b64 = _b64url_encode(hmac.new(secret, payload_b64.encode("ascii"), hashlib.sha256).digest())
    if not hmac.compare_digest(sig_b64, expected_sig_b64):
        raise AsyncSubagentError(
            "Invalid subagent capability token signature.",
            status_code=403,
            error_code="invalid_subagent_capability",
        )
    try:
        decoded = json.loads(_b64url_decode(payload_b64).decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise AsyncSubagentError(
            "Invalid subagent capability token payload.",
            status_code=403,
            error_code="invalid_subagent_capability",
        ) from exc
    if not isinstance(decoded, Mapping) or decoded.get("v") != 1:
        raise AsyncSubagentError(
            "Unsupported subagent capability token version.",
            status_code=403,
            error_code="invalid_subagent_capability",
        )
    scope = decoded.get("scope")
    if scope not in {"session", "owner"}:
        raise AsyncSubagentError(
            "Invalid subagent capability token scope.",
            status_code=403,
            error_code="invalid_subagent_capability",
        )
    sid = decoded.get("sid")
    if not isinstance(sid, str) or not _OPAQUE_SESSION_ID_RE.match(sid) or sid in {".", ".."}:
        raise AsyncSubagentError(
            "Invalid subagent capability token session.",
            status_code=403,
            error_code="invalid_subagent_capability",
        )
    if not hmac.compare_digest(sid, expected_parent_session_id):
        raise AsyncSubagentError(
            "Subagent capability token is not bound to this parent session.",
            status_code=403,
            error_code="capability_session_mismatch",
        )
    now = int(time.time())
    iat = decoded.get("iat")
    if type(iat) is not int or iat < 0 or iat > now + 60:
        raise AsyncSubagentError(
            "Invalid subagent capability token timestamp.",
            status_code=403,
            error_code="invalid_subagent_capability",
        )
    exp = decoded.get("exp")
    if scope == "owner":
        if type(exp) is not int or exp <= iat or exp - iat > SUBAGENT_OWNER_TOKEN_MAX_TTL_SEC or exp < now:
            raise AsyncSubagentError(
                "Owner subagent capability token is expired or invalid.",
                status_code=403,
                error_code="invalid_subagent_capability",
            )
    elif exp is not None and (type(exp) is not int or exp < now):
        raise AsyncSubagentError(
            "Subagent capability token is expired.",
            status_code=403,
            error_code="invalid_subagent_capability",
        )
    goal_id = decoded.get("gid")
    if goal_id is not None and not isinstance(goal_id, str):
        raise AsyncSubagentError(
            "Invalid subagent capability token goal.",
            status_code=403,
            error_code="invalid_subagent_capability",
        )
    ws_raw = decoded.get("ws")
    workspace_root: Path | None = None
    if scope == "session":
        if not isinstance(ws_raw, str) or not ws_raw.strip() or "\x00" in ws_raw or not Path(ws_raw).is_absolute():
            raise AsyncSubagentError(
                "Session capability token lacks a valid workspace root.",
                status_code=403,
                error_code="invalid_subagent_capability",
            )
        workspace_root = Path(ws_raw).expanduser().resolve()
    elif ws_raw is not None:
        if not isinstance(ws_raw, str) or not ws_raw.strip() or "\x00" in ws_raw or not Path(ws_raw).is_absolute():
            raise AsyncSubagentError(
                "Owner capability token has an invalid workspace root.",
                status_code=403,
                error_code="invalid_subagent_capability",
            )
        workspace_root = Path(ws_raw).expanduser().resolve()
    return SubagentCapability(
        scope=scope,
        parent_session_id=sid,
        goal_id=goal_id,
        workspace_root=workspace_root,
    )


def is_async_subagent_session(session: Mapping[str, Any] | None) -> bool:
    """Return True when session metadata identifies an async subagent session."""
    return isinstance(session, Mapping) and isinstance(session.get("async_subagent"), Mapping)


class AsyncSubagentError(ValueError):
    """Typed HTTP-mappable error for async subagent operations."""

    def __init__(self, message: str, *, status_code: int = 400, error_code: str = "invalid_request") -> None:
        super().__init__(message)
        self.status_code = status_code
        self.error_code = error_code


def _require_opaque_session_id(value: object, *, field: str) -> str:
    if not isinstance(value, str):
        raise AsyncSubagentError(f"{field} must be a valid opaque identifier.", status_code=400, error_code="invalid_id")
    token = value.strip()
    if (
        not token
        or token in {".", ".."}
        or "%" in token
        or "/" in token
        or "\\" in token
        or not _OPAQUE_SESSION_ID_RE.match(token)
    ):
        raise AsyncSubagentError(f"{field} must be a valid opaque identifier.", status_code=400, error_code="invalid_id")
    return token


def _acquire_spawn_parent_lock(parent_session_id: str) -> threading.Lock:
    with _CALLBACK_LOCKS_GUARD:
        entry = _SPAWN_PARENT_LOCKS.get(parent_session_id)
        if entry is None:
            lock = threading.Lock()
            _SPAWN_PARENT_LOCKS[parent_session_id] = (lock, 1)
        else:
            lock, refs = entry
            _SPAWN_PARENT_LOCKS[parent_session_id] = (lock, refs + 1)
    lock.acquire()
    return lock


def _release_spawn_parent_lock(parent_session_id: str, lock: threading.Lock) -> None:
    lock.release()
    with _CALLBACK_LOCKS_GUARD:
        entry = _SPAWN_PARENT_LOCKS.get(parent_session_id)
        if entry is None:
            return
        cur_lock, refs = entry
        if cur_lock is not lock:
            return
        if refs <= 1:
            _SPAWN_PARENT_LOCKS.pop(parent_session_id, None)
        else:
            _SPAWN_PARENT_LOCKS[parent_session_id] = (cur_lock, refs - 1)


def _acquire_callback_lock(child_session_id: str) -> threading.Lock:
    with _CALLBACK_LOCKS_GUARD:
        entry = _CALLBACK_LOCKS.get(child_session_id)
        if entry is None:
            lock = threading.Lock()
            _CALLBACK_LOCKS[child_session_id] = (lock, 1)
        else:
            lock, refs = entry
            _CALLBACK_LOCKS[child_session_id] = (lock, refs + 1)
    lock.acquire()
    return lock


def _release_callback_lock(child_session_id: str, lock: threading.Lock, *, evict: bool = False) -> None:
    lock.release()
    with _CALLBACK_LOCKS_GUARD:
        entry = _CALLBACK_LOCKS.get(child_session_id)
        if entry is None:
            return
        cur_lock, refs = entry
        if cur_lock is not lock:
            return
        if refs <= 1 and (evict or len(_CALLBACK_LOCKS) > 512):
            _CALLBACK_LOCKS.pop(child_session_id, None)
        else:
            _CALLBACK_LOCKS[child_session_id] = (cur_lock, max(0, refs - 1))


def _status_for_diagnostic_code(code: str) -> int:
    if code in {"max_active_children_exceeded", "max_global_active_children_exceeded"}:
        return 429
    if code == "max_depth_exceeded":
        return 409
    return 400


def _runtime_endpoint_for_agent(plan_agent_id: str) -> tuple[str, str]:
    """Map TS-validated agent id to the ChatRuntimeController endpoint & adapter kind."""
    endpoint = "claude-code" if plan_agent_id == "claude" else plan_agent_id
    if endpoint == "codex":
        return endpoint, "codex_app_server"
    if endpoint == "antigravity":
        return endpoint, "antigravity_ls"
    if endpoint == "claude-code":
        return endpoint, "oar_runtime"
    if endpoint in OAR_CHAT_RUNTIME_BY_AGENT_ID:
        return endpoint, "oar_runtime"
    raise AsyncSubagentError(
        f"Unsupported async subagent agent_id: {plan_agent_id}",
        status_code=400,
        error_code="unsupported_agent",
    )


def _derive_parent_permission_mode(parent: Mapping[str, Any]) -> str:
    """Derive the permission ceiling from the parent session without ever escalating."""
    parent_meta = parent.get("async_subagent")
    if isinstance(parent_meta, Mapping) and isinstance(parent_meta.get("permission_mode"), str):
        return str(parent_meta["permission_mode"])
    if parent.get("manager_runtime_profile") == "trusted_owner":
        return "unrestricted_explicit"
    project_context = parent.get("project_context")
    if isinstance(project_context, Mapping):
        grant = project_context.get("grant")
        if grant == "workspace_read":
            return "read_only"
        if grant == "workspace_write":
            return "workspace_write"
    if parent.get("managed_permission_mode") == "read_only":
        return "read_only"
    if parent.get("managed_agent_id") is not None and parent.get("session_mode") == CHAT_SESSION_MODE_MANAGED:
        return "unrestricted_explicit"
    return "read_only"


def _resolve_session_workspace(session: Mapping[str, Any] | None, *, fallback: Path | None = None) -> Path:
    if isinstance(session, Mapping):
        for candidate in (
            session.get("managed_workspace_path"),
            (session.get("async_subagent") or {}).get("workspace_path")
            if is_async_subagent_session(session)
            else None,
            (session.get("project_context") or {}).get("workspace_path")
            if isinstance(session.get("project_context"), Mapping)
            else None,
        ):
            if isinstance(candidate, str) and candidate.strip():
                return Path(candidate.strip()).expanduser().resolve()
    return (fallback or Path.cwd()).resolve()


def _resolve_session_objective(session: Mapping[str, Any] | None) -> str:
    if isinstance(session, Mapping):
        if is_async_subagent_session(session):
            meta = session["async_subagent"]
            if isinstance(meta.get("role"), str) and meta["role"].strip():
                return f"Async subagent role: {meta['role'].strip()}"
        goal_id = session.get("goal_id")
        if isinstance(goal_id, str) and goal_id.strip():
            return f"Goal: {goal_id.strip()}"
    return "LoopX conversation"


def _resolve_parent_wake_context(controller: Any, parent: Mapping[str, Any] | None) -> tuple[Path, str]:
    """Resolve parent workspace and objective via shared session_context, with safe fallback."""
    if isinstance(parent, Mapping):
        from .session_open import session_context

        registry_path = getattr(controller, "registry_path", None)

        def _goal_context(goal_id: str) -> dict[str, object]:
            if registry_path is not None and Path(registry_path).is_file():
                from .server import _goal_public_context, _load_registry_and_goal

                return _goal_public_context(*_load_registry_and_goal(Path(registry_path), goal_id))
            raise LookupError("registry unavailable")

        try:
            ctx = session_context(controller, dict(parent), _goal_context)
            project = ctx.get("project")
            objective = str(ctx.get("objective") or ctx.get("title") or "").strip()
            if isinstance(project, Path):
                return project, objective or _resolve_session_objective(parent)
            if isinstance(project, str) and project.strip():
                return Path(project.strip()).expanduser().resolve(), objective or _resolve_session_objective(parent)
        except Exception:  # noqa: BLE001 - fall back when registry/goal metadata is absent in tests/recovery.
            pass
    return _resolve_session_workspace(parent), _resolve_session_objective(parent)


def _latest_turn_for_session(store: Any, session: Mapping[str, Any]) -> dict[str, Any] | None:
    session_id = str(session.get("session_id") or "")
    active_turn_id = session.get("active_turn_id")
    if isinstance(active_turn_id, str) and active_turn_id.strip():
        turn = store.load_turn(session_id, active_turn_id)
        if turn is not None:
            return turn
    turns_dir = store._session_dir(session_id) / "turns"
    if not turns_dir.is_dir():
        return None
    best: dict[str, Any] | None = None
    best_key: tuple[int, Any, str] | None = None
    for path in turns_dir.glob("*.json"):
        try:
            turn = store.load_turn(session_id, path.stem)
        except (OSError, ValueError, KeyError):
            continue
        if not isinstance(turn, dict):
            continue
        raw_ts = ""
        for field in ("last_activity_at", "completed_at", "created_at"):
            val = turn.get(field)
            if isinstance(val, str) and val.strip():
                raw_ts = val.strip()
                break
        c_key = chronology_key(raw_ts)
        key = (c_key[0], c_key[1], str(turn.get("turn_id") or path.stem))
        if best is None or best_key is None or key >= best_key:
            best = turn
            best_key = key
    return best


def _turn_timestamp(turn: Mapping[str, Any] | None) -> str:
    if not isinstance(turn, Mapping):
        return ""
    for field in ("completed_at", "last_activity_at", "created_at"):
        raw = turn.get(field)
        if isinstance(raw, str) and raw.strip():
            return raw.strip()
    return ""


def _turn_sort_key(turn: Mapping[str, Any] | None, turn_id: str) -> tuple[int, Any, str]:
    c_key = chronology_key(_turn_timestamp(turn))
    return (c_key[0], c_key[1], turn_id)


def _terminal_turns_for_session(store: Any, session: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Return all terminal turns for a session in deterministic chronological order."""
    session_id = str(session.get("session_id") or "")
    if not session_id:
        return []
    turns_dir = store._session_dir(session_id) / "turns"
    if not turns_dir.is_dir():
        return []
    found: list[tuple[tuple[int, Any, str], dict[str, Any]]] = []
    for path in turns_dir.glob("*.json"):
        try:
            turn = store.load_turn(session_id, path.stem)
        except (OSError, ValueError, KeyError):
            continue
        if not isinstance(turn, dict):
            continue
        if turn.get("status") not in TERMINAL_TURN_STATES:
            continue
        turn_id = str(turn.get("turn_id") or path.stem)
        found.append((_turn_sort_key(turn, turn_id), turn))
    found.sort(key=lambda item: item[0])
    return [turn for _, turn in found]


def _turn_is_already_settled(
    meta: Mapping[str, Any],
    turn_id: str,
    turn: Mapping[str, Any] | None = None,
) -> bool:
    raw_settled = meta.get("settled_callback_turn_ids")
    if isinstance(raw_settled, list) and turn_id in raw_settled:
        return True
    watermark = meta.get("settled_callback_watermark")
    turn_ts = _turn_timestamp(turn)
    if turn_ts and isinstance(watermark, str) and "|" in watermark:
        wm_ts, wm_id = watermark.rsplit("|", 1)
        t_key = chronology_key(turn_ts)
        w_key = chronology_key(wm_ts.strip())
        if t_key[0] == 1 and w_key[0] == 1 and (t_key[1], turn_id) <= (w_key[1], wm_id):
            return True
    if isinstance(raw_settled, list):
        return False
    return meta.get("callback_state") in {"delivered", "skipped"}


def _unsettled_terminal_turns(store: Any, session: Mapping[str, Any]) -> list[dict[str, Any]]:
    meta = session.get("async_subagent")
    if not isinstance(meta, Mapping):
        return []
    return [
        turn
        for turn in _terminal_turns_for_session(store, session)
        if (tid := str(turn.get("turn_id") or "")) and not _turn_is_already_settled(meta, tid, turn)
    ]


def _extract_turn_summary(
    store: Any,
    session_id: str,
    turn: Mapping[str, Any] | None,
    *,
    meta: Mapping[str, Any] | None = None,
) -> str:
    # Prefer durable turn snapshot fields so retries across restarts produce the
    # exact same callback payload (avoiding require_matching_replay conflicts).
    turn_id = str(turn.get("turn_id") or "") if isinstance(turn, Mapping) else ""
    if isinstance(meta, Mapping) and isinstance(meta.get("callback_summary"), str):
        summary_turn_id = meta.get("callback_summary_turn_id")
        if summary_turn_id is None or (turn_id and summary_turn_id == turn_id):
            return str(meta["callback_summary"])
    if isinstance(turn, Mapping):
        response = turn.get("response")
        if isinstance(response, Mapping) and isinstance(response.get("message"), str) and response["message"].strip():
            return response["message"].strip()
        if isinstance(turn.get("error"), str) and turn["error"].strip():
            return turn["error"].strip()
    try:
        messages = store.messages(session_id)
    except (OSError, ValueError, KeyError):
        return ""
    for msg in reversed(messages):
        if turn_id and msg.get("turn_id") not in (None, turn_id):
            continue
        if msg.get("role") in {"agent", "error"} and isinstance(msg.get("text"), str) and msg["text"].strip():
            return msg["text"].strip()
    return ""


def _count_active_children(store: Any, parent_session_id: str) -> tuple[int, int]:
    """Return (per_parent_active, global_active) counts across async subagent sessions."""
    parent_active = 0
    global_active = 0
    for _, row in store.iter_session_metadata():
        if not is_async_subagent_session(row):
            continue
        meta = row["async_subagent"]
        if row.get("status") == "closed":
            continue
        latest_turn = _latest_turn_for_session(store, row)
        is_active = (
            latest_turn.get("status") not in TERMINAL_TURN_STATES
            if latest_turn is not None
            else bool(row.get("active_turn_id"))
        )
        if not is_active:
            continue
        global_active += 1
        if meta.get("parent_session_id") == parent_session_id:
            parent_active += 1
    return parent_active, global_active


def _parent_status_for_callback(store: Any, parent: Mapping[str, Any] | None) -> str:
    if parent is None:
        return "missing"
    if parent.get("status") == "closed":
        return "closed"
    active_turn_id = parent.get("active_turn_id")
    if isinstance(active_turn_id, str) and active_turn_id.strip():
        parent_session_id = str(parent.get("session_id") or "")
        turn = store.load_turn(parent_session_id, active_turn_id)
        if turn is not None and turn.get("status") not in TERMINAL_TURN_STATES:
            return "busy"
    return "idle"


def _resolve_explicit_session_workspace(controller: Any, parent: Mapping[str, Any]) -> Path | None:
    """Resolve an explicit absolute parent workspace without ever falling back to Path.cwd()."""
    for candidate in (
        parent.get("managed_workspace_path"),
        (parent.get("async_subagent") or {}).get("workspace_path")
        if is_async_subagent_session(parent)
        else None,
        (parent.get("project_context") or {}).get("workspace_path")
        if isinstance(parent.get("project_context"), Mapping)
        else None,
        parent.get("cwd"),
    ):
        if isinstance(candidate, str):
            text = candidate.strip()
            if text and "\x00" not in text:
                path = Path(text).expanduser()
                if path.is_absolute():
                    return path.resolve()

    registry_path = getattr(controller, "registry_path", None)
    goal_id = parent.get("goal_id")
    if isinstance(goal_id, str) and goal_id.strip() and registry_path is not None and Path(registry_path).is_file():
        try:
            from .server import _load_registry_and_goal

            _registry, goal = _load_registry_and_goal(Path(registry_path), goal_id.strip())
        except Exception:  # noqa: BLE001 - fail closed below when goal cannot be loaded.
            return None
        repo = goal.get("repo") if isinstance(goal, Mapping) else None
        if isinstance(repo, str):
            repo_text = repo.strip()
            if repo_text and "\x00" not in repo_text:
                repo_path = Path(repo_text).expanduser()
                if repo_path.is_absolute():
                    resolved = repo_path.resolve()
                    if resolved.is_dir():
                        return resolved
    return None


def _resolve_authorized_workspace_root(
    controller: Any,
    parent: Mapping[str, Any],
    capability: SubagentCapability,
) -> Path:
    if capability.workspace_root is not None:
        return capability.workspace_root.expanduser().resolve()
    explicit = _resolve_explicit_session_workspace(controller, parent)
    if explicit is None:
        raise AsyncSubagentError(
            "Cannot authorize workspace root for parent session.",
            status_code=403,
            error_code="workspace_authorization_unavailable",
        )
    return explicit


def _validate_contained_workspace(raw_workspace: str | None, auth_root: Path) -> Path:
    resolved_root = auth_root.expanduser().resolve()
    if not raw_workspace:
        if not resolved_root.is_dir():
            raise AsyncSubagentError(
                f"Workspace directory does not exist: {resolved_root}",
                status_code=400,
                error_code="invalid_workspace_path",
            )
        return resolved_root
    if "\x00" in raw_workspace:
        raise AsyncSubagentError("workspace_path contains invalid bytes.", status_code=400, error_code="invalid_workspace_path")
    resolved_cwd = Path(raw_workspace).expanduser().resolve()
    if not resolved_cwd.is_dir():
        raise AsyncSubagentError(
            f"Workspace directory does not exist: {resolved_cwd}",
            status_code=400,
            error_code="invalid_workspace_path",
        )
    try:
        resolved_cwd.relative_to(resolved_root)
    except ValueError as exc:
        raise AsyncSubagentError(
            "workspace_path must stay within the authorized parent workspace root.",
            status_code=403,
            error_code="workspace_outside_parent",
        ) from exc
    return resolved_cwd


def spawn_async_subagent(
    controller: Any,
    *,
    parent_session_id: str,
    capability: SubagentCapability,
    role: str,
    prompt: str,
    agent_id: str | None = None,
    model: str | None = None,
    reasoning_effort: str | None = None,
    workspace_path: str | None = None,
    callback_mode: str = "auto_wake",
) -> dict[str, Any]:
    """Create an independent child ChatSession and dispatch its Turn without blocking."""
    parent_sid = _require_opaque_session_id(parent_session_id, field="parent_session_id")
    if not hmac.compare_digest(capability.parent_session_id, parent_sid):
        raise AsyncSubagentError(
            "Subagent capability token is not bound to this parent session.",
            status_code=403,
            error_code="capability_session_mismatch",
        )
    parent_sid = capability.parent_session_id

    # Serialize count -> plan -> create_session -> create_queued_turn under both
    # a per-parent lock and the global spawn lock, while keeping worker dispatch
    # (`resume_session_queue`) strictly outside locks to prevent deadlocks.
    parent_lock = _acquire_spawn_parent_lock(parent_sid)
    try:
        with _SPAWN_GLOBAL_LOCK:
            parent = controller.store.load_session(parent_sid)
            if parent is None:
                raise AsyncSubagentError("Parent chat session was not found.", status_code=404, error_code="parent_not_found")
            if parent.get("status") == "closed":
                raise AsyncSubagentError("Parent chat session is closed.", status_code=409, error_code="parent_closed")
            if capability.scope == "session" and capability.goal_id != parent.get("goal_id"):
                raise AsyncSubagentError(
                    "Subagent capability token goal does not match parent session.",
                    status_code=403,
                    error_code="capability_goal_mismatch",
                )

            parent_meta = parent.get("async_subagent") if isinstance(parent.get("async_subagent"), Mapping) else {}
            parent_depth = parent_meta.get("depth", 0)
            if type(parent_depth) is not int or parent_depth < 0:
                parent_depth = 0
            parent_turn_id = parent.get("active_turn_id") if isinstance(parent.get("active_turn_id"), str) else None
            parent_permission_mode = _derive_parent_permission_mode(parent)
            active_child_count, global_active_child_count = _count_active_children(controller.store, parent_sid)

            try:
                plan = effect_runtime_result(
                    "async_subagent.spawn.plan",
                    {
                        "parent_session_id": parent_sid,
                        "parent_turn_id": parent_turn_id,
                        "goal_id": parent.get("goal_id"),
                        "parent_agent_id": parent.get("agent_id"),
                        "parent_permission_mode": parent_permission_mode,
                        "parent_depth": parent_depth,
                        "active_child_count": active_child_count,
                        "global_active_child_count": global_active_child_count,
                        "role": role,
                        "prompt": prompt,
                        "agent_id": agent_id,
                        "model": model,
                        "reasoning_effort": reasoning_effort,
                        "workspace_path": workspace_path,
                        "callback_mode": callback_mode,
                    },
                )
            except EffectRuntimeRejected as exc:
                raise AsyncSubagentError(
                    str(exc),
                    status_code=_status_for_diagnostic_code(exc.diagnostic_code),
                    error_code=exc.diagnostic_code,
                ) from exc

            auth_root = _resolve_authorized_workspace_root(controller, parent, capability)
            resolved_cwd = _validate_contained_workspace(
                str(plan["workspace_path"]) if plan.get("workspace_path") else None,
                auth_root,
            )

            runtime_agent_id, adapter_kind = _runtime_endpoint_for_agent(str(plan["agent_id"]))
            effective_permission = str(plan.get("permission_mode") or "read_only")
            if adapter_kind == "oar_runtime" and effective_permission != "unrestricted_explicit":
                raise AsyncSubagentError(
                    "Read-only parent sessions cannot escalate to unrestricted OAR subagent runtimes.",
                    status_code=403,
                    error_code="permission_escalation_denied",
                )

            child_id = str(plan["child_id"])
            child_meta = {
                **dict(plan["async_subagent_meta"]),
                "workspace_path": str(resolved_cwd),
                "requested_agent_id": str(plan["agent_id"]),
                "permission_mode": effective_permission,
                "callback_revision": 0,
                "settled_callback_turn_ids": [],
            }
            child_session = controller.store.create_async_subagent_session(
                session_id=child_id,
                goal_id=parent.get("goal_id"),
                agent_id=runtime_agent_id,
                adapter_kind=adapter_kind,
                upstream_thread_id=f"pending-{child_id}",
                channel_id=str(plan["child_channel_id"]),
                session_mode=CHAT_SESSION_MODE_MANAGED,
                requested_agent_model_id=plan.get("model"),
                requested_agent_reasoning_effort=plan.get("reasoning_effort"),
                async_subagent=child_meta,
            )

            child_turn, _ = controller.store.create_queued_turn(
                child_id,
                client_turn_id=f"subagent_start_{child_id}",
                message=str(plan["prompt"]),
                origin="subagent_spawn",
            )
    finally:
        _release_spawn_parent_lock(parent_sid, parent_lock)

    controller.resume_session_queue(
        session_id=child_id,
        work_dir=resolved_cwd,
        objective=f"Async subagent role: {plan['role']}",
    )

    return {
        "ok": True,
        "child_session_id": str(child_session["session_id"]),
        "child_turn_id": str(child_turn["turn_id"]),
        "status": "running",
        "parent_session_id": parent_sid,
        "role": str(plan["role"]),
        "agent_id": str(plan["agent_id"]),
        "permission_mode": effective_permission,
        "model": plan.get("model"),
        "reasoning_effort": plan.get("reasoning_effort"),
        "callback_mode": str(plan["callback_mode"]),
        "channel_id": str(plan["child_channel_id"]),
    }


def _callback_revision(meta: Mapping[str, Any]) -> int:
    rev = meta.get("callback_revision", 0)
    return rev if type(rev) is int and rev >= 0 else 0


def _persist_callback_meta_cas(
    store: Any,
    child_session_id: str,
    *,
    expected_callback_state: str,
    expected_callback_revision: int,
    add_settled_turn_id: str | None = None,
    callback_state: str | None = None,
    callback_reason: str | None = None,
    callback_turn_id: str | None = None,
    delivered_at: str | None = None,
    callback_summary: str | None = None,
    callback_summary_turn_id: str | None = None,
) -> dict[str, Any]:
    changes: dict[str, Any] = {}
    if callback_state is not None:
        changes["callback_state"] = callback_state
    if callback_reason is not None:
        changes["callback_reason"] = callback_reason
    if callback_turn_id is not None:
        changes["callback_turn_id"] = callback_turn_id
    if delivered_at is not None:
        changes["delivered_at"] = delivered_at
    if callback_summary is not None:
        changes["callback_summary"] = callback_summary
    if callback_summary_turn_id is not None:
        changes["callback_summary_turn_id"] = callback_summary_turn_id
    return store.update_async_subagent_callback(
        child_session_id,
        expected_callback_state=expected_callback_state,
        expected_callback_revision=expected_callback_revision,
        add_settled_turn_id=add_settled_turn_id,
        **changes,
    )


def settle_async_subagent_callback(
    controller: Any,
    child_session_id: str,
    child_turn_id: str,
) -> dict[str, Any] | None:
    """Idempotently deliver or skip a child's terminal callback to its parent session.

    Uses store-level CAS (`expected_callback_state` + `expected_callback_revision`)
    so concurrent callbacks or cancellations cannot overwrite each other.
    Always fail-open: callback glitches must never corrupt child turn completion.
    """
    settled_terminal = False
    lock = _acquire_callback_lock(child_session_id)
    try:
        store = controller.store
        for _attempt in range(3):
            child = store.load_session(child_session_id)
            if child is None:
                return None
            if not is_async_subagent_session(child):
                return None
            meta = child["async_subagent"]
            current_state = str(meta.get("callback_state") or "pending")
            current_revision = _callback_revision(meta)
            turn = store.load_turn(child_session_id, child_turn_id)
            if turn is None or turn.get("status") not in TERMINAL_TURN_STATES:
                return None

            parent_session_id = str(meta.get("parent_session_id") or "")
            if not parent_session_id:
                return None
            parent = store.load_session(parent_session_id)
            parent_status = _parent_status_for_callback(store, parent)
            turn_already_settled = _turn_is_already_settled(meta, child_turn_id, turn)
            summary = _extract_turn_summary(store, child_session_id, turn, meta=meta)
            model = child.get("agent_model_id") or child.get("requested_agent_model_id")
            plan = effect_runtime_result(
                "async_subagent.callback.plan",
                {
                    "child_session_id": child_session_id,
                    "child_turn_id": child_turn_id,
                    "parent_session_id": parent_session_id,
                    "role": meta.get("role") or "Subagent",
                    "agent_id": meta.get("requested_agent_id") or child.get("agent_id") or "unknown",
                    "model": model,
                    "child_status": str(turn.get("status")),
                    "child_summary": summary,
                    "error_code": turn.get("error_code"),
                    "parent_status": parent_status,
                    "callback_mode": meta.get("callback_mode") or "auto_wake",
                    "existing_callback_state": current_state,
                    "turn_already_settled": turn_already_settled,
                },
            )
            action = plan.get("action")
            if action == "noop_already_settled":
                settled_terminal = True
                return plan
            if action == "skip":
                next_state = current_state if current_state == "delivered" else "skipped"
                try:
                    _persist_callback_meta_cas(
                        store,
                        child_session_id,
                        expected_callback_state=current_state,
                        expected_callback_revision=current_revision,
                        add_settled_turn_id=child_turn_id,
                        callback_state=next_state,
                        callback_reason=str(plan.get("reason") or ""),
                    )
                except ChatSessionConflictError:
                    continue
                settled_terminal = True
                return plan
            if action == "deliver":
                sanitized_summary = str(plan.get("callback_summary") or "")
                has_matching_summary = (
                    isinstance(meta.get("callback_summary"), str)
                    and meta.get("callback_summary") == sanitized_summary
                    and meta.get("callback_summary_turn_id") == child_turn_id
                )
                if not has_matching_summary:
                    try:
                        updated = _persist_callback_meta_cas(
                            store,
                            child_session_id,
                            expected_callback_state=current_state,
                            expected_callback_revision=current_revision,
                            callback_summary=sanitized_summary,
                            callback_summary_turn_id=child_turn_id,
                        )
                    except ChatSessionConflictError:
                        continue
                    updated_meta = updated.get("async_subagent")
                    if isinstance(updated_meta, Mapping):
                        current_state = str(updated_meta.get("callback_state") or current_state)
                        current_revision = _callback_revision(updated_meta)
                callback_turn, _ = store.create_queued_turn(
                    parent_session_id,
                    client_turn_id=str(plan["client_ingress_id"]),
                    message=str(plan["message"]),
                    origin="subagent_callback",
                )
                try:
                    _persist_callback_meta_cas(
                        store,
                        child_session_id,
                        expected_callback_state=current_state,
                        expected_callback_revision=current_revision,
                        add_settled_turn_id=child_turn_id,
                        callback_state="delivered",
                        callback_turn_id=str(callback_turn["turn_id"]),
                        delivered_at=utc_now(),
                        callback_summary=sanitized_summary,
                        callback_summary_turn_id=child_turn_id,
                    )
                except ChatSessionConflictError:
                    continue
                parent_cwd, parent_objective = _resolve_parent_wake_context(controller, parent)
                controller.resume_session_queue(
                    session_id=parent_session_id,
                    work_dir=parent_cwd,
                    objective=parent_objective,
                )
                settled_terminal = True
                return {**plan, "callback_turn_id": str(callback_turn["turn_id"])}
            return plan
        return None
    except Exception:  # noqa: BLE001 - fail-open so child terminal state stays intact.
        LOGGER.warning(
            "Async subagent callback settlement failed for child=%s turn=%s",
            child_session_id,
            child_turn_id,
            exc_info=True,
        )
        return None
    finally:
        _release_callback_lock(child_session_id, lock, evict=settled_terminal)


def recover_pending_async_subagent_callbacks(controller: Any) -> int:
    """Deliver all unsettled terminal-turn callbacks across all async subagent sessions."""
    settled = 0
    for _, row in controller.store.iter_session_metadata():
        if not is_async_subagent_session(row):
            continue
        child_session_id = str(row.get("session_id") or "")
        if not child_session_id:
            continue
        for terminal_turn in _unsettled_terminal_turns(controller.store, row):
            child_turn_id = str(terminal_turn.get("turn_id") or "")
            if not child_turn_id:
                continue
            result = settle_async_subagent_callback(controller, child_session_id, child_turn_id)
            if isinstance(result, Mapping) and result.get("action") in {"deliver", "skip"}:
                settled += 1
    return settled


def _raw_child_row(store: Any, row: Mapping[str, Any]) -> dict[str, Any]:
    child_session_id = str(row.get("session_id") or "")
    meta = dict(row.get("async_subagent") or {})
    latest_turn = _latest_turn_for_session(store, row)
    summary_preview = _extract_turn_summary(store, child_session_id, latest_turn, meta=meta) if latest_turn else ""
    return {
        "session_id": child_session_id,
        "status": row.get("status"),
        "active_turn_id": row.get("active_turn_id"),
        "agent_id": meta.get("requested_agent_id") or row.get("agent_id"),
        "agent_model_id": row.get("agent_model_id"),
        "requested_agent_model_id": row.get("requested_agent_model_id"),
        "agent_reasoning_effort": row.get("agent_reasoning_effort"),
        "requested_agent_reasoning_effort": row.get("requested_agent_reasoning_effort"),
        "created_at": row.get("created_at"),
        "updated_at": row.get("updated_at"),
        "last_activity_at": row.get("last_activity_at"),
        "last_error_code": row.get("last_error_code"),
        "async_subagent": meta,
        "latest_turn": (
            {
                "turn_id": latest_turn.get("turn_id"),
                "status": latest_turn.get("status"),
                "error_code": latest_turn.get("error_code"),
            }
            if isinstance(latest_turn, Mapping)
            else None
        ),
        "summary_preview": summary_preview,
    }


def list_async_subagents(
    controller: Any,
    parent_session_id: str,
    *,
    allow_settle: bool = False,
) -> dict[str, Any]:
    parent_sid = _require_opaque_session_id(parent_session_id, field="parent_session_id")
    parent = controller.store.load_session(parent_sid)
    if parent is None:
        raise AsyncSubagentError("Parent chat session was not found.", status_code=404, error_code="parent_not_found")
    raw_items: list[dict[str, Any]] = []
    for _, row in controller.store.iter_session_metadata():
        if not is_async_subagent_session(row):
            continue
        meta = row["async_subagent"]
        if meta.get("parent_session_id") != parent_sid:
            continue
        # Only owner-authenticated callers may opportunistically settle a
        # terminal child whose callback is still pending.
        child_id = str(row.get("session_id") or "")
        if allow_settle and child_id:
            unsettled = _unsettled_terminal_turns(controller.store, row)
            if unsettled:
                for terminal_turn in unsettled:
                    tid = str(terminal_turn.get("turn_id") or "")
                    if tid:
                        settle_async_subagent_callback(controller, child_id, tid)
                refreshed = controller.store.load_session(child_id)
                if refreshed is not None:
                    row = refreshed
        raw_items.append(_raw_child_row(controller.store, row))
    return effect_runtime_result(
        "async_subagent.list.project",
        {"parent_session_id": parent_sid, "items": raw_items},
    )


def _require_owned_child(store: Any, parent_session_id: str, child_session_id: str) -> dict[str, Any]:
    parent_sid = _require_opaque_session_id(parent_session_id, field="parent_session_id")
    child_sid = _require_opaque_session_id(child_session_id, field="child_session_id")
    child = store.load_session(child_sid)
    if child is None:
        raise AsyncSubagentError("Async subagent session was not found.", status_code=404, error_code="subagent_not_found")
    meta = child.get("async_subagent")
    if not isinstance(meta, Mapping) or meta.get("parent_session_id") != parent_sid:
        raise AsyncSubagentError("Async subagent session was not found.", status_code=404, error_code="subagent_not_found")
    return child


def read_async_subagent(controller: Any, parent_session_id: str, child_session_id: str) -> dict[str, Any]:
    child = _require_owned_child(controller.store, parent_session_id, child_session_id)
    parent_sid = _require_opaque_session_id(parent_session_id, field="parent_session_id")
    child_sid = str(child["session_id"])
    projected = effect_runtime_result(
        "async_subagent.list.project",
        {"parent_session_id": parent_sid, "items": [_raw_child_row(controller.store, child)]},
    )
    item = (projected.get("subagents") or [None])[0]
    raw_messages = controller.store.messages(child_sid)[-100:]
    raw_texts = [
        str(msg.get("text") or "")[:8000]
        for msg in raw_messages
        if isinstance(msg, Mapping)
    ]
    # Transcript text is returned to read-only link viewers; apply the same
    # capability-token/secret redaction as callbacks and list projections.
    redacted = effect_runtime_result(
        "async_subagent.redact_text",
        {"texts": raw_texts},
    )
    redacted_texts = redacted.get("texts") if isinstance(redacted, Mapping) else None
    if not isinstance(redacted_texts, list) or len(redacted_texts) != len(raw_texts):
        raise AsyncSubagentError(
            "subagent transcript redaction unavailable",
            status_code=503,
            error_code="subagent_redaction_failed",
        )
    messages = [
        {
            "id": str(msg.get("id") or msg.get("message_id") or ""),
            "role": str(msg.get("role") or "agent"),
            "text": redacted_texts[index],
            "turn_id": msg.get("turn_id"),
            "created_at": msg.get("created_at"),
        }
        for index, msg in enumerate(raw_messages)
        if isinstance(msg, Mapping)
    ]
    return {"ok": True, "subagent": item, "messages": messages}


def cancel_async_subagent(controller: Any, parent_session_id: str, child_session_id: str) -> dict[str, Any]:
    child = _require_owned_child(controller.store, parent_session_id, child_session_id)
    child_sid = str(child["session_id"])
    latest_turn = _latest_turn_for_session(controller.store, child)
    if latest_turn is None:
        raise AsyncSubagentError("Async subagent has no active turn.", status_code=409, error_code="no_active_turn")
    turn_id = str(latest_turn["turn_id"])
    status = str(latest_turn.get("status") or "")
    if status in TERMINAL_TURN_STATES:
        settle_async_subagent_callback(controller, child_sid, turn_id)
        return read_async_subagent(controller, parent_session_id, child_sid)
    if status == "queued":
        updated = controller.store.update_turn(
            child_sid,
            turn_id,
            expected_statuses={"queued"},
            status="interrupted",
            error_code=None,
            error=None,
            completed_at=utc_now(),
            last_activity_at=utc_now(),
        )
        if updated is not None:
            controller.store.append_event(child_sid, turn_id, kind="turn.interrupted", payload={})
            controller.store.release_active_turn(
                child_sid, turn_id, last_activity_at=utc_now(), last_error_code=None
            )
            settle_async_subagent_callback(controller, child_sid, turn_id)
            return read_async_subagent(controller, parent_session_id, child_sid)
    controller.interrupt_turn(session_id=child_sid, turn_id=turn_id)
    settle_async_subagent_callback(controller, child_sid, turn_id)
    return read_async_subagent(controller, parent_session_id, child_sid)
