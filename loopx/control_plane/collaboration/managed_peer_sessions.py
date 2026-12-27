"""Read-only discovery of Core `managed_runtime` Chat sessions for peer routing.

Filesystem discovery and service-root bridging live here as thin host I/O;
classification, Goal-instance isolation, lifecycle state mapping, and public-safe
runtime metadata projection are owned by TypeScript (`peer_route_selection.ts`).
No directory, lock, or Chat store file is ever created or mutated.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
import json
import os
from pathlib import Path
import plistlib
from typing import Any
from xml.parsers.expat import ExpatError

from ...agent_registry import registered_agent_ids_for_goal
from ...paths import resolve_runtime_root
from ...registry import registry_goals
from ..agents.host_thread_activity import (
    HostThreadActivity,
    HostThreadObserver,
    HostThreadState,
    HostThreadUnknownReason,
)
from ..effect_runtime import effect_runtime_result
from ..projects.registry_codec import decode_registry_snapshot
from .collaboration_regular_file_io import (
    DEFAULT_COLLABORATION_MAX_BYTES,
    SESSION_METADATA_MAX_BYTES,
    assert_regular_directory,
    read_regular_file_bytes,
    read_regular_file_text,
)

CHAT_RUNTIME_ROOTS_ENV = "LOOPX_CHAT_RUNTIME_ROOTS"
MANAGED_RUNTIME_HOST_SURFACE = "managed_runtime"

_SESSION_METADATA_KEYS = (
    "schema_version",
    "session_id",
    "session_mode",
    "goal_id",
    "goal_instance_id",
    "managed_agent_id",
    "status",
    "active_turn_id",
    "continue_goal",
    "updated_at",
    "last_activity_at",
    "adapter_kind",
    "executor_endpoint_id",
    "agent_model_id",
    "agent_reasoning_effort",
)


@dataclass(frozen=True)
class ManagedPeerSessionSnapshot:
    active_bindings: tuple[dict[str, str], ...]
    archived_bindings: tuple[dict[str, str], ...]
    activities: Mapping[str, HostThreadActivity]
    runtime_details: Mapping[str, dict[str, Any]]
    corrupt_session_ids: frozenset[str]


_EMPTY_SNAPSHOT = ManagedPeerSessionSnapshot(
    active_bindings=(),
    archived_bindings=(),
    activities={},
    runtime_details={},
    corrupt_session_ids=frozenset(),
)


def _same_resolved_path(left: Path, right: Path) -> bool:
    try:
        return left.expanduser().resolve() == right.expanduser().resolve()
    except OSError:
        return False


def _linked_registry_path(raw_value: Any, *, anchor_dir: Path) -> Path | None:
    text = str(raw_value or "").strip()
    if not text:
        return None
    candidate = Path(text).expanduser()
    if not candidate.is_absolute():
        candidate = anchor_dir / candidate
    try:
        return candidate.resolve()
    except OSError:
        return None


def _service_chat_runtime_root_for_registry(
    registry_path: Path,
    *,
    user_home: Path | None = None,
) -> Path | None:
    """Resolve a LaunchAgent `com.loopx.chat` runtime root only when proven linked to `registry_path`."""
    home = Path.home() if user_home is None else user_home
    plist_path = home / "Library" / "LaunchAgents" / "com.loopx.chat.plist"
    try:
        plist_bytes = read_regular_file_bytes(
            plist_path,
            max_bytes=SESSION_METADATA_MAX_BYTES,
            label="LaunchAgent plist",
        )
        payload = plistlib.loads(plist_bytes)
        if not isinstance(payload, dict):
            return None
        from ...hosts.managed_service_runtime import _service_command

        options, _ = _service_command(payload, expected_command="chat")
        raw_reg = options.get("--registry")
        if not raw_reg:
            return None
        service_reg = Path(raw_reg).expanduser()
        if not service_reg.is_absolute():
            return None
        service_reg_bytes = read_regular_file_bytes(
            service_reg,
            max_bytes=DEFAULT_COLLABORATION_MAX_BYTES,
            label="service registry",
        )
        target_reg = registry_path.expanduser().resolve()
        service_doc: dict[str, Any] | None = None
        linked = _same_resolved_path(service_reg, target_reg)
        if not linked:
            service_doc = decode_registry_snapshot(service_reg, service_reg_bytes)
            anchor = service_reg.parent
            for goal in registry_goals(service_doc):
                for key in ("source_registry", "authority_registry"):
                    resolved_link = _linked_registry_path(goal.get(key), anchor_dir=anchor)
                    if resolved_link is not None and resolved_link == target_reg:
                        linked = True
                        break
                if linked:
                    break
        if not linked:
            return None
        raw_root = options.get("--runtime-root")
        if raw_root:
            root = Path(raw_root).expanduser()
            return root.resolve() if root.is_absolute() else None
        if service_doc is None:
            service_doc = decode_registry_snapshot(service_reg, service_reg_bytes)
        return resolve_runtime_root(service_doc, None, registry_path=service_reg).expanduser().resolve()
    except (OSError, ValueError, TypeError, plistlib.InvalidFileException, ExpatError):
        return None


def discover_chat_runtime_roots(
    *,
    registry_path: Path | None = None,
    registry_snapshot: Mapping[str, Any] | None = None,
    runtime_root: Path | str | None = None,
    chat_runtime_roots: Sequence[Path | str] | None = None,
    env: Mapping[str, str] | None = None,
    user_home: Path | None = None,
) -> list[Path]:
    """Return deduplicated non-symlink runtime roots whose `chat/sessions` may hold Goal sessions."""
    effective_env = os.environ if env is None else env
    candidates: list[Path] = []
    if chat_runtime_roots:
        for item in chat_runtime_roots:
            if item:
                candidates.append(Path(item).expanduser())
    if runtime_root:
        candidates.append(Path(runtime_root).expanduser())
    elif registry_path is not None:
        doc = dict(registry_snapshot) if isinstance(registry_snapshot, Mapping) else None
        if doc is None:
            try:
                raw_registry = read_regular_file_bytes(
                    registry_path.expanduser(),
                    max_bytes=DEFAULT_COLLABORATION_MAX_BYTES,
                    label="registry",
                )
                doc = decode_registry_snapshot(registry_path, raw_registry)
            except (OSError, ValueError, TypeError):
                doc = None
        if doc is not None:
            try:
                candidates.append(resolve_runtime_root(doc, None, registry_path=registry_path).expanduser())
            except (OSError, ValueError, TypeError):
                pass

    explicit_env = effective_env.get(CHAT_RUNTIME_ROOTS_ENV)
    if explicit_env is not None:
        for part in explicit_env.split(os.pathsep):
            if part.strip():
                candidates.append(Path(part.strip()).expanduser())
    elif registry_path is not None:
        service_root = _service_chat_runtime_root_for_registry(
            registry_path, user_home=user_home,
        )
        if service_root is not None:
            candidates.append(service_root)

    roots: list[Path] = []
    seen: set[Path] = set()
    for candidate in candidates:
        try:
            if candidate.is_symlink():
                continue
            resolved = candidate.resolve()
        except OSError:
            continue
        if resolved not in seen:
            seen.add(resolved)
            roots.append(resolved)
    return roots


def _scan_session_metadata(roots: Sequence[Path]) -> tuple[list[dict[str, Any]], frozenset[str]]:
    rows: list[dict[str, Any]] = []
    corrupt: set[str] = set()
    for root in roots:
        chat_dir = root / "chat"
        sessions_dir = chat_dir / "sessions"
        try:
            if not assert_regular_directory(
                sessions_dir,
                allow_missing=True,
                anchor=root,
                label="managed peer sessions directory",
            ):
                continue
            with os.scandir(sessions_dir) as entries:
                session_dirs = sorted(
                    (entry.name, Path(entry.path))
                    for entry in entries
                    if entry.is_dir(follow_symlinks=False)
                )
        except OSError:
            continue
        for dir_name, session_dir in session_dirs:
            meta_path = session_dir / "session.json"
            try:
                text = read_regular_file_text(
                    meta_path,
                    max_bytes=SESSION_METADATA_MAX_BYTES,
                    anchor=sessions_dir,
                    label="managed peer session metadata",
                )
                payload = json.loads(text)
            except FileNotFoundError:
                continue
            except (OSError, UnicodeDecodeError, ValueError):
                corrupt.add(dir_name)
                continue
            if not isinstance(payload, dict):
                corrupt.add(dir_name)
                continue
            if payload.get("session_id") != dir_name:
                corrupt.add(dir_name)
                continue
            # Preserve missing fields so a legacy row differs from an explicit null.
            rows.append({key: payload[key] for key in _SESSION_METADATA_KEYS if key in payload})
    return rows, frozenset(corrupt)


def _activity_from_payload(raw: Mapping[str, Any]) -> HostThreadActivity:
    state_raw = str(raw.get("state") or "")
    last_event_at = raw.get("last_event_at")
    stamp = last_event_at if isinstance(last_event_at, str) and last_event_at else None
    if state_raw == HostThreadState.IDLE.value:
        return HostThreadActivity(state=HostThreadState.IDLE, last_event_at=stamp)
    if state_raw == HostThreadState.TURN_OPEN.value:
        return HostThreadActivity(state=HostThreadState.TURN_OPEN, last_event_at=stamp)
    if state_raw == HostThreadState.ARCHIVED.value:
        return HostThreadActivity(state=HostThreadState.ARCHIVED, last_event_at=stamp)
    return HostThreadActivity(
        state=HostThreadState.UNKNOWN,
        reason=HostThreadUnknownReason.RECORD_UNRECOGNIZED,
        last_event_at=stamp,
    )


def observe_managed_peer_sessions(
    *,
    goals: Iterable[Any],
    registry_path: Path | None = None,
    registry_snapshot: Mapping[str, Any] | None = None,
    runtime_root: Path | str | None = None,
    chat_runtime_roots: Sequence[Path | str] | None = None,
    env: Mapping[str, str] | None = None,
    user_home: Path | None = None,
) -> ManagedPeerSessionSnapshot:
    """Discover and classify Core `managed_runtime` peer sessions without writing to disk."""
    goal_scopes: list[dict[str, Any]] = []
    for goal in goals:
        if not isinstance(goal, Mapping):
            continue
        gid = str(goal.get("id") or "").strip()
        if not gid:
            continue
        coordination = goal.get("coordination")
        has_registered_list = isinstance(coordination, Mapping) and isinstance(
            coordination.get("registered_agents"), list
        )
        goal_scopes.append(
            {
                "goal_id": gid,
                "goal_instance_id": goal.get("goal_instance_id"),
                "check_registered": has_registered_list,
                "registered_agents": registered_agent_ids_for_goal(dict(goal)) if has_registered_list else [],
            }
        )
    if not goal_scopes:
        return _EMPTY_SNAPSHOT

    roots = discover_chat_runtime_roots(
        registry_path=registry_path,
        registry_snapshot=registry_snapshot,
        runtime_root=runtime_root,
        chat_runtime_roots=chat_runtime_roots,
        env=env,
        user_home=user_home,
    )
    if not roots:
        return _EMPTY_SNAPSHOT

    raw_sessions, corrupt_ids = _scan_session_metadata(roots)
    if not raw_sessions and not corrupt_ids:
        return _EMPTY_SNAPSHOT

    profile_id = (
        registry_snapshot.get("profile_id")
        if isinstance(registry_snapshot, Mapping)
        else None
    )
    evaluated = effect_runtime_result(
        "collaboration.peer_host_route.managed_sessions",
        {
            "profile_id": profile_id,
            "goals": goal_scopes,
            "sessions": raw_sessions,
        },
    )
    activities: dict[str, HostThreadActivity] = {}
    runtime_details: dict[str, dict[str, Any]] = {}
    for item in evaluated.get("sessions", []):
        if not isinstance(item, Mapping):
            continue
        tid = str(item.get("thread_id") or "")
        if not tid:
            continue
        raw_activity = item.get("activity")
        if isinstance(raw_activity, Mapping):
            activities[tid] = _activity_from_payload(raw_activity)
        raw_detail = item.get("runtime_detail")
        if isinstance(raw_detail, Mapping):
            runtime_details[tid] = dict(raw_detail)

    active = tuple(
        {
            "goal_id": str(row["goal_id"]),
            "agent_id": str(row["agent_id"]),
            "host_surface": str(row["host_surface"]),
            "thread_id": str(row["thread_id"]),
        }
        for row in evaluated.get("active_bindings", [])
        if isinstance(row, Mapping)
    )
    archived = tuple(
        {
            "goal_id": str(row["goal_id"]),
            "agent_id": str(row["agent_id"]),
            "host_surface": str(row["host_surface"]),
            "thread_id": str(row["thread_id"]),
        }
        for row in evaluated.get("archived_bindings", [])
        if isinstance(row, Mapping)
    )
    return ManagedPeerSessionSnapshot(
        active_bindings=active,
        archived_bindings=archived,
        activities=activities,
        runtime_details=runtime_details,
        corrupt_session_ids=corrupt_ids - set(activities),
    )


def managed_runtime_thread_observers(
    snapshot: ManagedPeerSessionSnapshot,
) -> dict[str, HostThreadObserver]:
    """Build a read-only `HostThreadObserver` for Core `managed_runtime` sessions."""

    def observe(thread_ids: Iterable[str]) -> Mapping[str, HostThreadActivity]:
        observed: dict[str, HostThreadActivity] = {}
        for raw_id in thread_ids:
            tid = str(raw_id or "").strip()
            if not tid:
                continue
            if tid in snapshot.activities:
                observed[tid] = snapshot.activities[tid]
            elif tid in snapshot.corrupt_session_ids:
                observed[tid] = HostThreadActivity.unknown(
                    HostThreadUnknownReason.RECORD_UNRECOGNIZED
                )
        return observed

    return {MANAGED_RUNTIME_HOST_SURFACE: observe}
