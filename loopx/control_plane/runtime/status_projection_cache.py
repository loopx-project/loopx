from __future__ import annotations

import hashlib
import importlib
import json
from datetime import datetime
from pathlib import Path
from typing import Any

_LAZY_IMPORTS: dict[str, tuple[str, str]] = {
    "load_registry": ("...history", "load_registry"),
    "resolve_runtime_root": ("...paths", "resolve_runtime_root"),
    "write_json_atomic": ("...file_lock", "write_json_atomic"),
    "EffectRuntimeRejected": ("..effect_runtime", "EffectRuntimeRejected"),
    "serve_projection_envelope": ("..projection_envelope_facts", "serve_projection_envelope"),
    "normalize_required_capabilities": ("..todos.contract", "normalize_required_capabilities"),
    "protect_private_path": (".private_permissions", "protect_private_path"),
    "ensure_unlinked_directory_chain": (".safe_state_io", "ensure_unlinked_directory_chain"),
    "ensure_unlinked_regular_leaf": (".safe_state_io", "ensure_unlinked_regular_leaf"),
    "open_bounded_regular_file": (".safe_state_io", "open_bounded_regular_file"),
    "read_bounded_regular_bytes": (".safe_state_io", "read_bounded_regular_bytes"),
    "runtime_now_utc": (".time", "now_utc"),
    "runtime_now_utc_iso": (".time", "now_utc_iso"),
    "parse_timestamp": (".time", "parse_timestamp"),
}


def _resolve(name: str) -> Any:
    module_globals = globals()
    if name in module_globals:
        return module_globals[name]
    spec = _LAZY_IMPORTS.get(name)
    if spec is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr_name = spec
    return getattr(importlib.import_module(module_name, __package__), attr_name)


def __getattr__(name: str) -> Any:
    return _resolve(name)


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_LAZY_IMPORTS))


STATUS_PROJECTION_CACHE_SCHEMA_VERSION = "status_projection_cache_v0"
MAX_STATUS_PROJECTION_CACHE_BYTES = 32 * 1024 * 1024


def _normalized_available_capabilities(value: Any) -> list[str]:
    return sorted(_resolve("normalize_required_capabilities")(value))


def now_utc() -> datetime:
    return _resolve("runtime_now_utc")()


def now_utc_iso() -> str:
    return _resolve("runtime_now_utc_iso")()


def resolve_status_projection_cache_runtime_root(
    *,
    registry_path: Path,
    runtime_root_override: str | None,
) -> Path:
    registry = _resolve("load_registry")(registry_path)
    return _resolve("resolve_runtime_root")(
        registry,
        runtime_root_override,
        registry_path=registry_path,
    )


def status_projection_cache_dir(runtime_root: Path) -> Path:
    return runtime_root / "status-projection-cache"


def status_projection_cache_key(
    *,
    registry_path: Path,
    runtime_root: Path,
    limit: int,
    include_task_graph: bool,
    goal_id: str | None,
    available_capabilities: Any = None,
    agent_lane_id: str | None = None,
    include_presentation_projections: bool = True,
) -> str:
    request = {
        "schema_version": STATUS_PROJECTION_CACHE_SCHEMA_VERSION,
        "collector": "collect_status",
        "registry_path": str(registry_path.expanduser().resolve()),
        "runtime_root": str(runtime_root.expanduser()),
        "limit": max(0, int(limit)),
        "include_task_graph": bool(include_task_graph),
        "goal_id": str(goal_id or "").strip() or None,
        "agent_lane_id": str(agent_lane_id or "").strip() or None,
        "available_capabilities": _normalized_available_capabilities(
            available_capabilities
        ),
    }
    if not include_presentation_projections:
        # Decision-only payloads omit presentation projections; keep them out of
        # the default status key so a display read never serves a reduced view.
        request["presentation_projections"] = False
    encoded = json.dumps(
        request,
        ensure_ascii=True,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def status_projection_cache_path(runtime_root: Path, key: str) -> Path:
    return status_projection_cache_dir(runtime_root) / f"{key}.json"


def cached_goal_run_index_is_current(
    payload: dict[str, Any], *, runtime_root: Path, goal_id: str
) -> bool:
    """Fence scheduler cache reads against the durable Goal Run index.

    The status projection stores the index digest computed over raw index
    bytes. Hashing those bytes avoids reparsing run artifacts on a cache hit,
    while any new blocked-settlement or other Run forces a fresh projection.
    """

    if not goal_id or goal_id in {".", ".."} or Path(goal_id).name != goal_id:
        return False
    history = payload.get("run_history")
    goals = history.get("goals") if isinstance(history, dict) else None
    goal = next(
        (
            item
            for item in goals
            if isinstance(item, dict) and item.get("id") == goal_id
        ),
        None,
    ) if isinstance(goals, list) else None
    if not isinstance(goal, dict) or "index_digest" not in goal:
        return False
    expected = goal["index_digest"]
    if expected is not None and not isinstance(expected, str):
        return False
    index_path = runtime_root / "goals" / goal_id / "runs" / "index.jsonl"
    digest = hashlib.sha256()
    try:
        with _resolve("open_bounded_regular_file")(
            runtime_root, index_path, missing_ok=True
        ) as opened:
            if opened is None:
                return expected is None
            stream, _ = opened
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
    except (OSError, ValueError):
        return False
    return f"sha256:{digest.hexdigest()}" == expected


def status_projection_cache_metadata(
    *,
    registry_path: Path,
    runtime_root: Path,
    limit: int,
    include_task_graph: bool,
    goal_id: str | None,
    max_age_seconds: int,
    available_capabilities: Any = None,
    agent_lane_id: str | None = None,
    include_presentation_projections: bool = True,
) -> dict[str, Any]:
    key = status_projection_cache_key(
        registry_path=registry_path,
        runtime_root=runtime_root,
        limit=limit,
        include_task_graph=include_task_graph,
        goal_id=goal_id,
        available_capabilities=available_capabilities,
        agent_lane_id=agent_lane_id,
        include_presentation_projections=include_presentation_projections,
    )
    normalized_capabilities = _normalized_available_capabilities(
        available_capabilities
    )
    return {
        "schema_version": STATUS_PROJECTION_CACHE_SCHEMA_VERSION,
        "key": key,
        "path": str(status_projection_cache_path(runtime_root, key)),
        "max_age_seconds": max(0, int(max_age_seconds)),
        "goal_id": str(goal_id or "").strip() or None,
        "agent_lane_id": str(agent_lane_id or "").strip() or None,
        "limit": max(0, int(limit)),
        "include_task_graph": bool(include_task_graph),
        "available_capabilities": normalized_capabilities,
    }


def load_status_projection_cache(
    *,
    registry_path: Path,
    runtime_root: Path,
    limit: int,
    include_task_graph: bool,
    goal_id: str | None,
    max_age_seconds: int,
    available_capabilities: Any = None,
    agent_lane_id: str | None = None,
    include_presentation_projections: bool = True,
) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    metadata = status_projection_cache_metadata(
        registry_path=registry_path,
        runtime_root=runtime_root,
        limit=limit,
        include_task_graph=include_task_graph,
        goal_id=goal_id,
        max_age_seconds=max_age_seconds,
        available_capabilities=available_capabilities,
        agent_lane_id=agent_lane_id,
        include_presentation_projections=include_presentation_projections,
    )
    path = Path(str(metadata["path"]))
    metadata["hit"] = False
    if max_age_seconds < 0:
        metadata["miss_reason"] = "disabled"
        return None, metadata
    try:
        raw_bytes = _resolve("read_bounded_regular_bytes")(
            runtime_root,
            path,
            max_bytes=MAX_STATUS_PROJECTION_CACHE_BYTES,
            missing_ok=True,
        )
        if raw_bytes is None:
            metadata["miss_reason"] = "missing"
            return None, metadata
        cache_record = json.loads(raw_bytes.decode("utf-8"))
    except (OSError, ValueError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        metadata["miss_reason"] = "unreadable"
        metadata["error"] = str(exc)
        return None, metadata
    if not isinstance(cache_record, dict):
        metadata["miss_reason"] = "invalid_record"
        return None, metadata
    if cache_record.get("schema_version") != STATUS_PROJECTION_CACHE_SCHEMA_VERSION:
        metadata["miss_reason"] = "schema_mismatch"
        return None, metadata
    generated_at = _resolve("parse_timestamp")(cache_record.get("generated_at"))
    if generated_at is None:
        metadata["miss_reason"] = "missing_generated_at"
        return None, metadata
    age_seconds = max(0.0, (now_utc() - generated_at).total_seconds())
    metadata["generated_at"] = cache_record.get("generated_at")
    metadata["age_seconds"] = age_seconds
    if age_seconds > max(0, int(max_age_seconds)):
        metadata["miss_reason"] = "expired"
        return None, metadata
    payload = cache_record.get("payload")
    if not isinstance(payload, dict):
        metadata["miss_reason"] = "missing_payload"
        return None, metadata
    envelope = payload.get("projection_envelope")
    if not isinstance(envelope, dict):
        metadata["miss_reason"] = "missing_projection_envelope"
        return None, metadata
    try:
        served_envelope = _resolve("serve_projection_envelope")(envelope)
    except _resolve("EffectRuntimeRejected") as exc:
        metadata["miss_reason"] = "invalid_projection_envelope"
        metadata["error"] = str(exc)
        return None, metadata
    metadata["hit"] = True
    metadata["miss_reason"] = None
    payload = dict(payload)
    payload["projection_envelope"] = served_envelope
    payload["projection_cache"] = dict(metadata)
    return payload, metadata


def write_status_projection_cache(
    *,
    registry_path: Path,
    runtime_root: Path,
    limit: int,
    include_task_graph: bool,
    goal_id: str | None,
    payload: dict[str, Any],
    max_age_seconds: int,
    available_capabilities: Any = None,
    agent_lane_id: str | None = None,
    include_presentation_projections: bool = True,
) -> dict[str, Any]:
    metadata = status_projection_cache_metadata(
        registry_path=registry_path,
        runtime_root=runtime_root,
        limit=limit,
        include_task_graph=include_task_graph,
        goal_id=goal_id,
        max_age_seconds=max_age_seconds,
        available_capabilities=available_capabilities,
        agent_lane_id=agent_lane_id,
        include_presentation_projections=include_presentation_projections,
    )
    path = Path(str(metadata["path"]))
    _resolve("ensure_unlinked_directory_chain")(
        runtime_root, path.parent, create=True, mode=0o700
    )
    _resolve("protect_private_path")(path.parent, directory=True)
    _resolve("ensure_unlinked_regular_leaf")(path)
    stored_payload = dict(payload)
    stored_payload.pop("projection_cache", None)
    record = {
        "schema_version": STATUS_PROJECTION_CACHE_SCHEMA_VERSION,
        "generated_at": now_utc_iso(),
        "payload": stored_payload,
    }
    _resolve("write_json_atomic")(
        path,
        record,
        mode=0o600,
        directory_mode=0o700,
        indent=2,
        sort_keys=True,
    )
    _resolve("protect_private_path")(path)
    metadata.update(
        {
            "hit": False,
            "written": True,
            "generated_at": record["generated_at"],
        }
    )
    return metadata
