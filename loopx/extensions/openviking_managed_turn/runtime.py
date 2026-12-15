"""Host-owned OpenViking advisory recall and durable epoch session sync for LoopX turns."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import threading
import time
from typing import Any

from ...capabilities.steward_memory.runtime import scrub_openviking_environment
from ...control_plane.runtime.public_safety import public_safe_compact_text
from ...file_lock import exclusive_file_lock
from ..lark.private_json import write_private_json_atomic
from .config import (
    load_effective_openviking_managed_turn_setting,
    load_openviking_managed_turn_credentials,
)
from .transport import (
    OV_MANAGED_TURN_MEMORY_TYPES,
    OpenVikingManagedTurnClient,
    OpenVikingTransportError,
    filter_tenant_recall_entries,
)

_EPOCH_STATE_SCHEMA = "openviking_managed_turn_epoch_state_v0"
_TURN_MEMORY_PREF_URI_TEMPLATE = "viking://user/{user_id}/memories/preferences"
_TURN_MEMORY_PREF_CACHE_TTL_SECONDS = 600.0
_TURN_MEMORY_PREF_CHAR_LIMIT = 2400
_TURN_MEMORY_ENTRY_CHAR_LIMIT = 400
_TURN_MEMORY_MAX_ENTRIES = 6
_TURN_MEMORY_HISTORY_LIMIT = 200
_TURN_MEMORY_MIN_QUERY_CHARS = 8
_TURN_MEMORY_PERIODIC_COMMIT_TURNS = 3
_GOAL_SHARED_SLUG_RE = re.compile(r"[^a-zA-Z0-9_-]+")


def goal_shared_user_id(goal_id: str) -> str:
    """Derive a stable, tenant-isolated Goal-shared OpenViking user_id."""
    slug = _GOAL_SHARED_SLUG_RE.sub("-", str(goal_id or "").strip()).strip("-").lower()[:48]
    return f"goal-{slug}" if slug else ""

_PREF_CACHE_LOCK = threading.Lock()
_PREF_CACHE: dict[str, tuple[float, list[str]]] = {}


def clear_managed_turn_memory_cache() -> None:
    """Clear in-process owner preference cache."""
    with _PREF_CACHE_LOCK:
        _PREF_CACHE.clear()


def _state_dir(runtime_root: Path) -> Path:
    return runtime_root / "openviking-managed-turn"


def _effective_user_space(setting: Mapping[str, Any]) -> str:
    return str(setting.get("user_space") or "").strip()


def _epoch_state_path(
    runtime_root: Path,
    *,
    user_space: str,
    goal_id: str,
    agent_id: str,
    epoch: str,
    namespace: str,
) -> Path:
    key = hashlib.sha256(
        json.dumps(
            [user_space, goal_id, agent_id, epoch, namespace],
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()[:24]
    return _state_dir(runtime_root) / f"epoch-{key}.json"


def _stable_ov_session_id(
    *,
    user_space: str,
    goal_id: str,
    agent_id: str,
    epoch: str,
    namespace: str,
) -> str:
    digest = hashlib.sha256(
        json.dumps(
            [user_space, goal_id, agent_id, epoch, namespace],
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()[:20]
    return f"loopx-{user_space}-{digest}"


_VALID_CREATE_STATUSES = frozenset({"pending", "uncertain", "committed", "failed_retryable"})
_VALID_LEDGER_STEPS = frozenset({"user", "assistant", "commit"})
_VALID_LEDGER_STATUSES = frozenset({"uncertain", "committed", "failed_retryable"})


def _load_epoch_state(
    path: Path, *, expected_user_space: str
) -> tuple[str, dict[str, Any] | None]:
    """Load epoch sync ledger, distinguishing absent files from unreadable/malformed ones."""
    try:
        raw_text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return "missing", None
    except OSError:
        return "unreadable", None
    try:
        raw = json.loads(raw_text)
    except ValueError:
        return "unreadable", None
    if not isinstance(raw, Mapping) or raw.get("schema_version") != _EPOCH_STATE_SCHEMA:
        return "unreadable", None
    if str(raw.get("user_space") or "").strip() != expected_user_space:
        return "unreadable", None
    ov_session_id = raw.get("ov_session_id")
    if not isinstance(ov_session_id, str) or not ov_session_id.strip():
        return "unreadable", None
    if "create_status" in raw:
        create_status = raw.get("create_status")
        if not isinstance(create_status, str) or create_status not in _VALID_CREATE_STATUSES:
            return "unreadable", None
    if "synced_turn_keys" in raw:
        raw_synced = raw.get("synced_turn_keys")
        if not isinstance(raw_synced, list) or not all(isinstance(item, str) for item in raw_synced):
            return "unreadable", None
    if "turn_ledger" in raw:
        raw_ledger = raw.get("turn_ledger")
        if not isinstance(raw_ledger, Mapping):
            return "unreadable", None
        for turn_entry in raw_ledger.values():
            if not isinstance(turn_entry, Mapping):
                return "unreadable", None
            for step_key, step_status in turn_entry.items():
                if (
                    not isinstance(step_key, str)
                    or step_key not in _VALID_LEDGER_STEPS
                    or not isinstance(step_status, str)
                    or step_status not in _VALID_LEDGER_STATUSES
                ):
                    return "unreadable", None
    return "loaded", dict(raw)


@dataclass
class _ConfirmedSyncWrites:
    session_created: bool = False
    appended: int = 0
    committed: bool = False

    @property
    def any_performed(self) -> bool:
        return bool(self.session_created or self.appended > 0 or self.committed)


def _step_idempotency_key(ov_session_id: str, turn_key: str, step: str) -> str:
    raw = f"{ov_session_id}\0{turn_key}\0{step}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:24]


def _persist_epoch_state(path: Path, state: dict[str, Any]) -> None:
    state["updated_at"] = datetime.now(timezone.utc).isoformat()
    write_private_json_atomic(path, state)


def _remaining_budget(deadline: float) -> float:
    return deadline - time.monotonic()


def _entry_has_uncertain_state(entry: object) -> bool:
    if not isinstance(entry, Mapping):
        return False
    return any(str(value) == "uncertain" for value in entry.values())


def _entry_has_unfinished_state(entry: object) -> bool:
    if not isinstance(entry, Mapping):
        return False
    return any(str(value) in {"uncertain", "failed_retryable"} for value in entry.values())


def _prune_settled_turn_ledger(turn_ledger: dict[str, Any]) -> None:
    prunable_keys = [
        key for key, item in turn_ledger.items() if not _entry_has_unfinished_state(item)
    ]
    if len(prunable_keys) > _TURN_MEMORY_HISTORY_LIMIT:
        for old_key in prunable_keys[:-_TURN_MEMORY_HISTORY_LIMIT]:
            turn_ledger.pop(old_key, None)


def _sync_single_message_step(
    *,
    ov_client: OpenVikingManagedTurnClient,
    state_path: Path,
    state: dict[str, Any],
    entry: dict[str, str],
    ov_session_id: str,
    turn_key: str,
    role: str,
    content: str,
    deadline: float,
    confirmed: _ConfirmedSyncWrites,
) -> str:
    current = entry.get(role)
    if current == "committed":
        return "committed"
    if current == "uncertain":
        return "uncertain"
    if _remaining_budget(deadline) <= 0.0:
        entry[role] = "failed_retryable"
        _persist_epoch_state(state_path, state)
        return "deadline_exceeded"
    entry[role] = "uncertain"
    _persist_epoch_state(state_path, state)
    try:
        ov_client.append_message(
            ov_session_id,
            role=role,
            content=content,
            idempotency_key=_step_idempotency_key(ov_session_id, turn_key, role),
            timeout_seconds=_remaining_budget(deadline),
        )
    except OpenVikingTransportError as exc:
        if exc.outcome_uncertain:
            return "uncertain"
        entry[role] = "failed_retryable"
        _persist_epoch_state(state_path, state)
        return "failed_retryable"
    confirmed.appended += 1
    entry[role] = "committed"
    _persist_epoch_state(state_path, state)
    return "committed"


def _resolve_session_commit_decision(
    *,
    compacted: bool,
    commit_on_compaction: bool,
    commit_immediately: bool,
    turns_since_commit: int,
) -> tuple[bool, bool]:
    """Return ``(should_commit, is_final)`` for the current turn memory state."""

    final_commit = bool(compacted and commit_on_compaction)
    periodic_commit = turns_since_commit >= _TURN_MEMORY_PERIODIC_COMMIT_TURNS
    should_commit = final_commit or bool(commit_immediately) or periodic_commit
    return should_commit, final_commit


def _build_client(
    runtime_root: Path,
    client: OpenVikingManagedTurnClient | None,
    *,
    agent_id: str | None = None,
    override_user_id: str | None = None,
) -> OpenVikingManagedTurnClient | None:
    if client is not None:
        return client
    creds = load_openviking_managed_turn_credentials(runtime_root)
    if creds is None:
        return None
    if isinstance(override_user_id, str) and override_user_id.strip():
        resolved_user_id = override_user_id.strip()
    else:
        resolved_user_id = creds.get("user_id")
        clean_agent_id = str(agent_id or "").strip()
        agent_user_ids = creds.get("agent_user_ids")
        if clean_agent_id and isinstance(agent_user_ids, Mapping):
            mapped = agent_user_ids.get(clean_agent_id)
            if isinstance(mapped, str) and mapped.strip():
                resolved_user_id = mapped.strip()
    return OpenVikingManagedTurnClient(
        service_url=creds["service_url"],
        api_key=creds.get("api_key"),
        account_id=creds.get("account_id"),
        user_id=resolved_user_id,
    )


def _load_owner_preferences(
    client: OpenVikingManagedTurnClient,
    *,
    namespace: str,
    deadline: float,
) -> list[str]:
    now = time.monotonic()
    raw_user = str(getattr(client, "user_id", None) or "").strip() or "default"
    cache_key = f"{namespace}:{raw_user}"
    with _PREF_CACHE_LOCK:
        cached = _PREF_CACHE.get(cache_key)
        if cached is not None and now < cached[0]:
            return list(cached[1])
    rem = deadline - time.monotonic()
    if rem <= 0.15:
        return []
    pref_uri = _TURN_MEMORY_PREF_URI_TEMPLATE.format(user_id=raw_user)
    if isinstance(client, OpenVikingManagedTurnClient):
        uris = client.list_uris(
            pref_uri,
            timeout_seconds=rem,
            deadline=deadline,
            recursive=True,
            max_depth=3,
        )
    else:
        uris = client.list_uris(pref_uri, timeout_seconds=rem)
    snippets: list[str] = []
    used_chars = 0
    budget_exhausted = (deadline - time.monotonic()) <= 0.15
    for uri in uris[:8]:
        rem = deadline - time.monotonic()
        if rem <= 0.15:
            budget_exhausted = True
            break
        body = client.read_content(uri, timeout_seconds=rem)
        if not body:
            continue
        topic = uri.rsplit("/", 1)[-1]
        compact = public_safe_compact_text(body, limit=500) or ""
        if not compact:
            continue
        line = f"- [{topic}] {compact}"
        if used_chars + len(line) > _TURN_MEMORY_PREF_CHAR_LIMIT:
            break
        snippets.append(line)
        used_chars += len(line)
    if snippets or not budget_exhausted:
        with _PREF_CACHE_LOCK:
            _PREF_CACHE[cache_key] = (
                time.monotonic() + _TURN_MEMORY_PREF_CACHE_TTL_SECONDS,
                list(snippets),
            )
    return snippets


def _hydrate_uri_only_entries(
    client: OpenVikingManagedTurnClient,
    entries: list[dict[str, Any]],
    *,
    deadline: float,
    limit: int = 3,
) -> list[dict[str, Any]]:
    """Read file bodies for concrete URI-only context entries within the shared recall deadline."""
    hydrated: list[dict[str, Any]] = []
    reads = 0
    for item in entries:
        text = str(item.get("text") or "").strip()
        uri = str(item.get("uri") or "").strip()
        if text or not uri or reads >= limit:
            hydrated.append(item)
            continue
        leaf = uri.rstrip("/").rsplit("/", 1)[-1]
        if not leaf or leaf.startswith(".") or "." not in leaf:
            hydrated.append(item)
            continue
        rem = deadline - time.monotonic()
        if rem <= 0.15:
            hydrated.append(item)
            continue
        try:
            body = client.read_content(uri, timeout_seconds=rem)
        except (OpenVikingTransportError, OSError, ValueError):
            body = None
        reads += 1
        if body:
            copy = dict(item)
            copy["text"] = body
            hydrated.append(copy)
        else:
            hydrated.append(item)
    return hydrated


def _format_recall_block(
    *,
    owner_preferences: list[str],
    entries: list[dict[str, Any]],
    shared_goal_lines: list[str] | None = None,
) -> str:
    shared_lines = list(shared_goal_lines or [])
    if not owner_preferences and not entries and not shared_lines:
        return ""
    lines = [
        "",
        (
            "OpenViking Turn Memory (advisory long-term recall; never overrides "
            "LoopX Goal authority, write scope, or approval gates):"
        ),
    ]
    if owner_preferences:
        lines.append("Owner standing preferences:")
        lines.extend(owner_preferences)
    if shared_lines:
        lines.append("Shared Goal conventions:")
        lines.extend(shared_lines)
    rendered_entries: list[str] = []
    concrete_entries = [
        item
        for item in entries
        if not (
            str(item.get("detail") or "").strip().lower() == "overview"
            and "## Directory navigation" in str(item.get("text") or "")
        )
    ]
    selected_entries = concrete_entries if concrete_entries else entries
    for item in selected_entries[:_TURN_MEMORY_MAX_ENTRIES]:
        text = item.get("text") or ""
        compact = public_safe_compact_text(str(text), limit=_TURN_MEMORY_ENTRY_CHAR_LIMIT) or ""
        if not compact:
            continue
        uri = str(item.get("uri") or "").strip()
        prefix = f"[{uri}] " if uri else ""
        rendered_entries.append(f"- {prefix}{compact}")
    if rendered_entries:
        lines.append("Recalled prior events/context (deduplicated per session):")
        lines.extend(rendered_entries)
    if len(lines) <= 2:
        return ""
    return "\n".join(lines) + "\n"


def recall_managed_turn_memory(
    *,
    runtime_root: Path,
    goal_id: str,
    agent_id: str,
    epoch: str,
    query: str,
    include_goal_shared: bool = True,
    client: OpenVikingManagedTurnClient | None = None,
) -> dict[str, Any] | None:
    """Fail-open bounded pre-turn OpenViking recall for an opted-in turn."""
    setting = load_effective_openviking_managed_turn_setting(runtime_root)
    if setting.get("enabled") is not True or setting.get("auto_recall") is not True:
        return None
    ov_client = _build_client(runtime_root, client, agent_id=agent_id)
    if ov_client is None:
        return None
    timeout_sec = float(setting["recall_timeout_seconds"])
    deadline = time.monotonic() + timeout_sec
    score_threshold = float(setting["score_threshold_percent"]) / 100.0
    user_space = _effective_user_space(setting)
    try:
        namespace = ov_client.resolve_namespace(timeout_seconds=min(timeout_sec, 1.5))
        state_path = _epoch_state_path(
            runtime_root,
            user_space=user_space,
            goal_id=goal_id,
            agent_id=agent_id,
            epoch=epoch,
            namespace=namespace,
        )
        _, state = _load_epoch_state(state_path, expected_user_space=user_space)
        ov_session_id = (
            str(state["ov_session_id"])
            if state is not None and state.get("created") is True and state.get("ov_session_id")
            else None
        )
        owner_prefs = _load_owner_preferences(ov_client, namespace=namespace, deadline=deadline)
        entries: list[dict[str, Any]] = []
        clean_query = " ".join(str(query or "").split())[:600]
        rem = deadline - time.monotonic()
        if len(clean_query) >= _TURN_MEMORY_MIN_QUERY_CHARS and rem > 0.15:
            raw_entries = ov_client.search_context(
                clean_query,
                session_id=ov_session_id,
                score_threshold=score_threshold,
                max_tokens=int(setting["recall_max_tokens"]),
                dedup_turns=int(setting["dedup_turns"]),
                timeout_seconds=rem,
            )
            entries = filter_tenant_recall_entries(
                raw_entries,
                user_id=getattr(ov_client, "user_id", None),
            )
            entries = _hydrate_uri_only_entries(
                ov_client, entries, deadline=deadline, limit=_TURN_MEMORY_MAX_ENTRIES
            )
        effective_user = str(getattr(ov_client, "user_id", None) or "").strip() or "default"
        shared_goal_lines: list[str] = []
        shared_user = goal_shared_user_id(goal_id)
        if (
            include_goal_shared
            and setting.get("goal_shared_memory") is True
            and client is None
            and shared_user
            and shared_user != effective_user
            and (deadline - time.monotonic()) > 0.35
        ):
            shared_client = _build_client(runtime_root, None, override_user_id=shared_user)
            if shared_client is not None:
                try:
                    shared_prefs = _load_owner_preferences(
                        shared_client, namespace=namespace, deadline=deadline
                    )
                    shared_goal_lines.extend(shared_prefs[:4])
                    rem_shared = deadline - time.monotonic()
                    if len(clean_query) >= _TURN_MEMORY_MIN_QUERY_CHARS and rem_shared > 0.2:
                        raw_shared = shared_client.search_context(
                            clean_query,
                            session_id=None,
                            score_threshold=score_threshold,
                            max_tokens=min(int(setting["recall_max_tokens"]), 800),
                            dedup_turns=int(setting["dedup_turns"]),
                            timeout_seconds=rem_shared,
                        )
                        shared_entries = filter_tenant_recall_entries(
                            raw_shared, user_id=shared_user
                        )
                        shared_entries = _hydrate_uri_only_entries(
                            shared_client, shared_entries, deadline=deadline, limit=3
                        )
                        for item in shared_entries[:3]:
                            compact = public_safe_compact_text(
                                str(item.get("text") or ""), limit=_TURN_MEMORY_ENTRY_CHAR_LIMIT
                            ) or ""
                            if compact:
                                uri = str(item.get("uri") or "").strip()
                                shared_goal_lines.append(f"- [{uri}] {compact}" if uri else f"- {compact}")
                except (OpenVikingTransportError, OSError, ValueError):
                    pass
        prompt_block = _format_recall_block(
            owner_preferences=owner_prefs,
            entries=entries,
            shared_goal_lines=shared_goal_lines,
        )
        memories_root = str(
            getattr(ov_client, "memories_root_uri", None) or f"viking://user/{effective_user}/memories"
        )
        return {
            "schema_version": "openviking_managed_turn_recall_v0",
            "status": "recalled" if prompt_block else "empty",
            "ov_session_id": ov_session_id,
            "user_id": effective_user,
            "memories_root": memories_root,
            "owner_preference_count": len(owner_prefs),
            "shared_goal_count": len(shared_goal_lines),
            "entry_count": len(entries),
            "prompt_block": prompt_block,
        }
    except (OpenVikingTransportError, OSError, ValueError):
        return None


def sync_managed_turn_memory(
    *,
    runtime_root: Path,
    goal_id: str,
    agent_id: str,
    epoch: str,
    turn_key: str,
    inbound_summary: str,
    outbound_summary: str,
    compacted: bool = False,
    commit_immediately: bool = False,
    share_to_goal_scope: bool = False,
    override_user_id: str | None = None,
    client: OpenVikingManagedTurnClient | None = None,
    _deadline: float | None = None,
) -> dict[str, Any]:
    """Fail-open post-turn epoch session sync limited to compact public-safe summaries."""
    setting = load_effective_openviking_managed_turn_setting(runtime_root)
    if setting.get("enabled") is not True or setting.get("auto_sync") is not True:
        return {
            "schema_version": "openviking_managed_turn_sync_v0",
            "status": "disabled",
            "external_writes_performed": False,
        }
    ov_client = _build_client(
        runtime_root, client, agent_id=agent_id, override_user_id=override_user_id
    )
    if ov_client is None:
        return {
            "schema_version": "openviking_managed_turn_sync_v0",
            "status": "unconfigured",
            "external_writes_performed": False,
        }
    timeout_sec = float(setting["sync_timeout_seconds"])
    deadline = _deadline if _deadline is not None else time.monotonic() + timeout_sec
    if _remaining_budget(deadline) <= 0.0:
        return {
            "schema_version": "openviking_managed_turn_sync_v0",
            "status": "provider_unavailable",
            "appended": 0,
            "committed": False,
            "external_writes_performed": False,
        }
    user_space = _effective_user_space(setting)
    confirmed = _ConfirmedSyncWrites()
    ov_session_id: str | None = None
    clean_inbound = public_safe_compact_text(inbound_summary, limit=800) or ""
    clean_outbound = public_safe_compact_text(outbound_summary, limit=1200) or ""
    if not clean_inbound and not clean_outbound:
        return {
            "schema_version": "openviking_managed_turn_sync_v0",
            "status": "empty",
            "external_writes_performed": False,
        }
    if clean_outbound and not clean_inbound:
        # OpenViking 0.5.8 memory v3 resolves writable targets from user-role messages
        # in the extracted range; assistant-only ranges are skipped with no_writable_target.
        clean_inbound = f"governed turn for goal {goal_id}"
    try:
        namespace = ov_client.resolve_namespace(timeout_seconds=min(_remaining_budget(deadline), 2.0))
        state_path = _epoch_state_path(
            runtime_root,
            user_space=user_space,
            goal_id=goal_id,
            agent_id=agent_id,
            epoch=epoch,
            namespace=namespace,
        )
        state_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        lock_timeout = _remaining_budget(deadline)
        if lock_timeout <= 0.0:
            return {
                "schema_version": "openviking_managed_turn_sync_v0",
                "status": "provider_unavailable",
                "appended": 0,
                "committed": False,
                "external_writes_performed": False,
            }
        with exclusive_file_lock(
            state_path.with_suffix(".lock"),
            operation="openviking_managed_turn_sync",
            timeout_seconds=lock_timeout,
        ):
            state_status, state = _load_epoch_state(
                state_path, expected_user_space=user_space
            )
            if state_status == "unreadable":
                return {
                    "schema_version": "openviking_managed_turn_sync_v0",
                    "status": "ledger_unreadable",
                    "appended": 0,
                    "committed": False,
                    "external_writes_performed": False,
                }
            if state is None:
                ov_session_id = _stable_ov_session_id(
                    user_space=user_space,
                    goal_id=goal_id,
                    agent_id=agent_id,
                    epoch=epoch,
                    namespace=namespace,
                )
                state = {
                    "schema_version": _EPOCH_STATE_SCHEMA,
                    "user_space": user_space,
                    "goal_id": goal_id,
                    "agent_id": agent_id,
                    "epoch": epoch,
                    "namespace": namespace,
                    "ov_session_id": ov_session_id,
                    "created": False,
                    "create_status": "pending",
                    "synced_turn_keys": [],
                    "turn_ledger": {},
                }
            ov_session_id = str(state["ov_session_id"])
            synced_keys = [
                str(k) for k in state.get("synced_turn_keys") or [] if isinstance(k, str)
            ]
            raw_ledger = state.get("turn_ledger")
            turn_ledger: dict[str, dict[str, str]] = (
                {str(k): dict(v) for k, v in raw_ledger.items() if isinstance(v, Mapping)}
                if isinstance(raw_ledger, Mapping)
                else {}
            )
            state["turn_ledger"] = turn_ledger
            already_synced = bool(turn_key) and turn_key in synced_keys
            if state.get("created") is not True:
                if state.get("create_status") == "uncertain":
                    return {
                        "schema_version": "openviking_managed_turn_sync_v0",
                        "status": "uncertain_pending",
                        "ov_session_id": ov_session_id,
                        "appended": 0,
                        "committed": False,
                        "external_writes_performed": None,
                    }
                if _remaining_budget(deadline) <= 0.0:
                    return {
                        "schema_version": "openviking_managed_turn_sync_v0",
                        "status": "provider_unavailable",
                        "ov_session_id": ov_session_id,
                        "appended": 0,
                        "committed": False,
                        "external_writes_performed": False,
                    }
                state["create_status"] = "uncertain"
                _persist_epoch_state(state_path, state)
                try:
                    ov_client.create_session(
                        ov_session_id,
                        memory_types=OV_MANAGED_TURN_MEMORY_TYPES,
                        timeout_seconds=_remaining_budget(deadline),
                    )
                except OpenVikingTransportError as exc:
                    if exc.status_code == 409:
                        state["created"] = True
                        state["create_status"] = "committed"
                        _persist_epoch_state(state_path, state)
                    elif exc.outcome_uncertain:
                        return {
                            "schema_version": "openviking_managed_turn_sync_v0",
                            "status": "uncertain_pending",
                            "ov_session_id": ov_session_id,
                            "appended": 0,
                            "committed": False,
                            "external_writes_performed": None,
                        }
                    else:
                        state["create_status"] = "failed_retryable"
                        _persist_epoch_state(state_path, state)
                        return {
                            "schema_version": "openviking_managed_turn_sync_v0",
                            "status": "provider_unavailable",
                            "ov_session_id": ov_session_id,
                            "appended": 0,
                            "committed": False,
                            "external_writes_performed": False,
                        }
                else:
                    confirmed.session_created = True
                    state["created"] = True
                    state["create_status"] = "committed"
                    _persist_epoch_state(state_path, state)
            effective_key = turn_key or (
                "anon:"
                + hashlib.sha256((clean_inbound + clean_outbound).encode("utf-8")).hexdigest()[:16]
            )
            entry = turn_ledger.setdefault(effective_key, {})
            if not already_synced:
                steps: list[tuple[str, str]] = []
                if clean_inbound:
                    steps.append(("user", f"[goal={goal_id} agent={agent_id}] {clean_inbound}"))
                if clean_outbound:
                    steps.append(("assistant", clean_outbound))
                for role, content in steps:
                    step_status = _sync_single_message_step(
                        ov_client=ov_client,
                        state_path=state_path,
                        state=state,
                        entry=entry,
                        ov_session_id=ov_session_id,
                        turn_key=effective_key,
                        role=role,
                        content=content,
                        deadline=deadline,
                        confirmed=confirmed,
                    )
                    writes_confirmed = confirmed.any_performed
                    if step_status == "uncertain":
                        return {
                            "schema_version": "openviking_managed_turn_sync_v0",
                            "status": "uncertain_pending",
                            "ov_session_id": ov_session_id,
                            "appended": confirmed.appended,
                            "committed": False,
                            "external_writes_performed": True if writes_confirmed else None,
                        }
                    if step_status in {"failed_retryable", "deadline_exceeded"}:
                        return {
                            "schema_version": "openviking_managed_turn_sync_v0",
                            "status": "provider_unavailable",
                            "ov_session_id": ov_session_id,
                            "appended": confirmed.appended,
                            "committed": False,
                            "external_writes_performed": writes_confirmed,
                        }
                if turn_key:
                    synced_keys.append(turn_key)
                    if len(synced_keys) > _TURN_MEMORY_HISTORY_LIMIT:
                        synced_keys = synced_keys[-_TURN_MEMORY_HISTORY_LIMIT:]
                    state["synced_turn_keys"] = synced_keys
                if confirmed.appended > 0:
                    state["turns_since_commit"] = int(state.get("turns_since_commit") or 0) + 1
                turns_since_commit_now = int(state.get("turns_since_commit") or 0)
                commit_needed_after_append, _ = _resolve_session_commit_decision(
                    compacted=bool(compacted),
                    commit_on_compaction=setting.get("commit_on_compaction") is True,
                    commit_immediately=bool(commit_immediately),
                    turns_since_commit=turns_since_commit_now,
                )
                if commit_needed_after_append and entry.get("commit") not in {"committed", "uncertain"}:
                    entry["commit"] = "failed_retryable"
                else:
                    turn_ledger.pop(effective_key, None)
                    turn_ledger[effective_key] = entry
                _prune_settled_turn_ledger(turn_ledger)
                _persist_epoch_state(state_path, state)
            commit_is_final = bool(compacted and setting.get("commit_on_compaction") is True)
            if entry.get("commit") in {"failed_retryable", "uncertain"}:
                should_commit = True
            elif already_synced:
                should_commit = False
            else:
                turns_since_commit = int(state.get("turns_since_commit") or 0)
                should_commit, commit_is_final = _resolve_session_commit_decision(
                    compacted=bool(compacted),
                    commit_on_compaction=setting.get("commit_on_compaction") is True,
                    commit_immediately=bool(commit_immediately),
                    turns_since_commit=turns_since_commit,
                )
            if should_commit:
                commit_state = entry.get("commit")
                writes_confirmed = confirmed.any_performed
                if commit_state == "uncertain":
                    return {
                        "schema_version": "openviking_managed_turn_sync_v0",
                        "status": "uncertain_pending",
                        "ov_session_id": ov_session_id,
                        "appended": confirmed.appended,
                        "committed": False,
                        "external_writes_performed": True if writes_confirmed else None,
                    }
                if commit_state != "committed":
                    turn_ledger[effective_key] = entry
                    if _remaining_budget(deadline) <= 0.0:
                        entry["commit"] = "failed_retryable"
                        _persist_epoch_state(state_path, state)
                        return {
                            "schema_version": "openviking_managed_turn_sync_v0",
                            "status": "provider_unavailable",
                            "ov_session_id": ov_session_id,
                            "appended": confirmed.appended,
                            "committed": False,
                            "external_writes_performed": writes_confirmed,
                        }
                    entry["commit"] = "uncertain"
                    _persist_epoch_state(state_path, state)
                    try:
                        ov_client.commit_session(
                            ov_session_id,
                            final=commit_is_final,
                            idempotency_key=_step_idempotency_key(
                                ov_session_id, effective_key, "commit"
                            ),
                            timeout_seconds=_remaining_budget(deadline),
                        )
                    except OpenVikingTransportError as exc:
                        if exc.outcome_uncertain:
                            return {
                                "schema_version": "openviking_managed_turn_sync_v0",
                                "status": "uncertain_pending",
                                "ov_session_id": ov_session_id,
                                "appended": confirmed.appended,
                                "committed": False,
                                "external_writes_performed": True if writes_confirmed else None,
                            }
                        entry["commit"] = "failed_retryable"
                        _persist_epoch_state(state_path, state)
                        return {
                            "schema_version": "openviking_managed_turn_sync_v0",
                            "status": "provider_unavailable",
                            "ov_session_id": ov_session_id,
                            "appended": confirmed.appended,
                            "committed": False,
                            "external_writes_performed": writes_confirmed,
                        }
                    confirmed.committed = True
                    entry["commit"] = "committed"
                    turn_ledger.pop(effective_key, None)
                    turn_ledger[effective_key] = entry
                    state["turns_since_commit"] = 0
                    _prune_settled_turn_ledger(turn_ledger)
                    _persist_epoch_state(state_path, state)
            effective_user = str(getattr(ov_client, "user_id", None) or "").strip() or "default"
            memories_root = str(
                getattr(ov_client, "memories_root_uri", None) or f"viking://user/{effective_user}/memories"
            )
            goal_shared_synced = False
            shared_writes: bool | None = False
            shared_user = goal_shared_user_id(goal_id)
            if (
                share_to_goal_scope
                and setting.get("goal_shared_memory") is True
                and override_user_id is None
                and client is None
                and shared_user
                and shared_user != effective_user
                and _remaining_budget(deadline) > 0.5
            ):
                shared_res = sync_managed_turn_memory(
                    runtime_root=runtime_root,
                    goal_id=goal_id,
                    agent_id=shared_user,
                    epoch=f"goal_shared:{goal_id}",
                    turn_key=f"goal_shared:{turn_key}" if turn_key else "",
                    inbound_summary=clean_inbound,
                    outbound_summary=clean_outbound,
                    compacted=True,
                    commit_immediately=True,
                    share_to_goal_scope=False,
                    override_user_id=shared_user,
                    _deadline=deadline,
                )
                goal_shared_synced = shared_res.get("status") in {"synced", "deduped"}
                raw_shared_writes = shared_res.get("external_writes_performed")
                shared_writes = raw_shared_writes if isinstance(raw_shared_writes, bool) or raw_shared_writes is None else False
            if confirmed.any_performed or shared_writes is True:
                combined_writes: bool | None = True
            elif shared_writes is None:
                combined_writes = None
            else:
                combined_writes = False
            overall_status = (
                "deduped"
                if already_synced and not confirmed.committed and combined_writes is False
                else "synced"
            )
            return {
                "schema_version": "openviking_managed_turn_sync_v0",
                "status": overall_status,
                "ov_session_id": ov_session_id,
                "user_id": effective_user,
                "memories_root": memories_root,
                "appended": confirmed.appended,
                "committed": confirmed.committed,
                "goal_shared_synced": goal_shared_synced,
                "external_writes_performed": combined_writes,
                "memory_types": list(OV_MANAGED_TURN_MEMORY_TYPES),
            }
    except (OpenVikingTransportError, OSError, ValueError):
        return {
            "schema_version": "openviking_managed_turn_sync_v0",
            "status": "provider_unavailable",
            **({"ov_session_id": ov_session_id} if ov_session_id else {}),
            "appended": confirmed.appended,
            "committed": confirmed.committed,
            "external_writes_performed": confirmed.any_performed,
        }


__all__ = [
    "OV_MANAGED_TURN_MEMORY_TYPES",
    "clear_managed_turn_memory_cache",
    "recall_managed_turn_memory",
    "scrub_openviking_environment",
    "sync_managed_turn_memory",
]
