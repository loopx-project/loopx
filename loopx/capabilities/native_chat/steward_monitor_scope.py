"""Locked persistence and conditional CAS writes for Steward monitor signal scopes."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
import json
from pathlib import Path
import re

from ...control_plane.effect_runtime import effect_runtime_result
from ...file_lock import exclusive_file_lock, write_json_atomic

_MONITOR_TARGET_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,119}$")


def steward_monitor_scope_path(
    runtime_root: Path, goal_id: str, target_key: str
) -> Path:
    safe_goal = str(goal_id or "").strip()
    if not safe_goal or "/" in safe_goal or "\\" in safe_goal or ".." in safe_goal:
        raise ValueError("invalid monitor scope goal_id")
    safe_key = str(target_key or "").strip()
    if not _MONITOR_TARGET_KEY_RE.fullmatch(safe_key):
        raise ValueError("invalid monitor scope target_key")
    return (
        Path(runtime_root).expanduser().resolve()
        / "steward-monitors"
        / safe_goal
        / "scopes"
        / f"{safe_key}.json"
    )


def steward_monitor_scope_lock(
    runtime_root: Path,
    goal_id: str,
    target_key: str,
    *,
    operation: str = "write_steward_monitor_scope",
) -> AbstractContextManager[Path]:
    """Serialize read-check-write operations on one monitor's signal scope."""
    path = steward_monitor_scope_path(runtime_root, goal_id, target_key)
    return exclusive_file_lock(path, operation=operation)


def normalize_steward_monitor_scope(
    signal_scope: Mapping[str, object] | None,
) -> dict[str, object] | None:
    if signal_scope is None:
        return None
    normalized = effect_runtime_result(
        "collaboration.steward.monitor.signal_scope.normalize",
        {"signal_scope": {str(k): v for k, v in signal_scope.items()}},
    ).get("signal_scope")
    if not isinstance(normalized, Mapping):
        return None
    return {str(k): v for k, v in normalized.items()}


def _read_steward_monitor_scope_file(path: Path) -> dict[str, object] | None:
    if not path.is_file():
        return None
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, Mapping):
        raise ValueError("invalid persisted steward monitor scope")
    return normalize_steward_monitor_scope(raw)


def _write_steward_monitor_scope_file(
    path: Path, normalized: dict[str, object]
) -> dict[str, object]:
    path.parent.mkdir(parents=True, exist_ok=True)
    write_json_atomic(path, normalized, mode=0o600, directory_mode=0o700, indent=None, separators=(",", ":"))
    return normalized


def read_steward_monitor_scope(
    runtime_root: Path, goal_id: str, target_key: str
) -> dict[str, object] | None:
    if not target_key or not _MONITOR_TARGET_KEY_RE.fullmatch(str(target_key)):
        return None
    return _read_steward_monitor_scope_file(
        steward_monitor_scope_path(runtime_root, goal_id, target_key)
    )


def session_delegation_filter(
    runtime_root: Path, session: Mapping[str, object] | None,
) -> Mapping[str, object]:
    """Use the original steward's saved preset, never a threshold from a handoff."""
    if not session:
        return {}
    context = session.get("steward_context") or session.get("steward_background_context")
    binding = context.get("binding_id") if isinstance(context, Mapping) else None
    if not isinstance(binding, str) or not binding:
        return {}
    scope = read_steward_monitor_scope(
        runtime_root, f"steward-agent-{binding}", "steward-delegation-followthrough",
    )
    policy = scope.get("delegation_filter") if scope else None
    return policy if isinstance(policy, Mapping) else {}


def write_steward_monitor_scope(
    runtime_root: Path,
    goal_id: str,
    target_key: str,
    signal_scope: Mapping[str, object],
) -> dict[str, object]:
    normalized = normalize_steward_monitor_scope(signal_scope)
    if normalized is None:
        raise ValueError("signal_scope cannot be empty")
    path = steward_monitor_scope_path(runtime_root, goal_id, target_key)
    with exclusive_file_lock(path, operation="write_steward_monitor_scope"):
        return _write_steward_monitor_scope_file(path, normalized)


def write_steward_monitor_scope_if(
    runtime_root: Path,
    goal_id: str,
    target_key: str,
    signal_scope: Mapping[str, object],
    *,
    predicate: Callable[[dict[str, object] | None], bool],
    operation: str = "write_steward_monitor_scope",
) -> tuple[bool, dict[str, object] | None]:
    """Conditionally persist a monitor signal scope under the per-target scope lock.

    Evaluates ``predicate(current_scope)`` while holding the exclusive lock on
    the target scope path. When ``predicate`` returns True, writes the
    normalized scope atomically and returns ``(True, written_scope)``;
    otherwise leaves the existing file untouched and returns
    ``(False, current_scope)``.
    """
    normalized = normalize_steward_monitor_scope(signal_scope)
    if normalized is None:
        raise ValueError("signal_scope cannot be empty")
    path = steward_monitor_scope_path(runtime_root, goal_id, target_key)
    with exclusive_file_lock(path, operation=operation):
        current_scope = _read_steward_monitor_scope_file(path)
        if not predicate(current_scope):
            return False, current_scope
        return True, _write_steward_monitor_scope_file(path, normalized)
