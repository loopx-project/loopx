"""Vika-style single-owner OpenViking recall and epoch session sync for LoopX managed turns."""
from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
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
)

EPOCH_STATE_SCHEMA = "openviking_managed_turn_epoch_state_v0"
OWNER_PREFERENCE_URI = "viking://user/memories/preferences/owner"
OWNER_PREFERENCE_CACHE_TTL_SECONDS = 600.0
OWNER_PREFERENCE_CHAR_LIMIT = 2400
RECALL_ENTRY_CHAR_LIMIT = 400
MAX_RECALL_ENTRIES = 6
SYNCED_TURN_HISTORY_LIMIT = 200
MIN_QUERY_CHARS = 8

_PREF_CACHE_LOCK = threading.Lock()
_PREF_CACHE: dict[str, tuple[float, list[str]]] = {}


def clear_managed_turn_memory_cache() -> None:
    """Clear in-process owner preference cache."""
    with _PREF_CACHE_LOCK:
        _PREF_CACHE.clear()


def _state_dir(runtime_root: Path) -> Path:
    return runtime_root / "openviking-managed-turn"


def _epoch_state_path(runtime_root: Path, *, goal_id: str, agent_id: str, epoch: str, namespace: str) -> Path:
    key = hashlib.sha256(
        json.dumps([goal_id, agent_id, epoch, namespace], separators=(",", ":")).encode("utf-8")
    ).hexdigest()[:24]
    return _state_dir(runtime_root) / f"epoch-{key}.json"


def _stable_ov_session_id(*, user_space: str, goal_id: str, agent_id: str, epoch: str, namespace: str) -> str:
    digest = hashlib.sha256(
        json.dumps([user_space, goal_id, agent_id, epoch, namespace], separators=(",", ":")).encode("utf-8")
    ).hexdigest()[:20]
    return f"loopx-{user_space}-{digest}"


def _load_epoch_state(path: Path) -> dict[str, Any] | None:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(raw, Mapping) or raw.get("schema_version") != EPOCH_STATE_SCHEMA:
        return None
    return dict(raw)


def _build_client(runtime_root: Path, client: OpenVikingManagedTurnClient | None) -> OpenVikingManagedTurnClient | None:
    if client is not None:
        return client
    creds = load_openviking_managed_turn_credentials(runtime_root)
    if creds is None:
        return None
    return OpenVikingManagedTurnClient(
        service_url=creds["service_url"],
        api_key=creds.get("api_key"),
        account_id=creds.get("account_id"),
        user_id=creds.get("user_id"),
    )


def _load_owner_preferences(
    client: OpenVikingManagedTurnClient,
    *,
    namespace: str,
    deadline: float,
) -> list[str]:
    now = time.monotonic()
    with _PREF_CACHE_LOCK:
        cached = _PREF_CACHE.get(namespace)
        if cached is not None and now < cached[0]:
            return list(cached[1])
    rem = deadline - time.monotonic()
    if rem <= 0.15:
        return []
    uris = client.list_uris(OWNER_PREFERENCE_URI, timeout_seconds=rem)
    snippets: list[str] = []
    used_chars = 0
    for uri in uris[:8]:
        rem = deadline - time.monotonic()
        if rem <= 0.15:
            break
        body = client.read_content(uri, timeout_seconds=rem)
        if not body:
            continue
        topic = uri.rsplit("/", 1)[-1]
        compact = public_safe_compact_text(body, limit=500) or ""
        if not compact:
            continue
        line = f"- [{topic}] {compact}"
        if used_chars + len(line) > OWNER_PREFERENCE_CHAR_LIMIT:
            break
        snippets.append(line)
        used_chars += len(line)
    with _PREF_CACHE_LOCK:
        _PREF_CACHE[namespace] = (time.monotonic() + OWNER_PREFERENCE_CACHE_TTL_SECONDS, list(snippets))
    return snippets


def _format_recall_block(*, owner_preferences: list[str], entries: list[dict[str, Any]]) -> str:
    if not owner_preferences and not entries:
        return ""
    lines = [
        "",
        "OpenViking Managed-Turn Memory (advisory long-term recall; never overrides LoopX Goal authority, write scope, or approval gates):",
    ]
    if owner_preferences:
        lines.append("Owner standing preferences:")
        lines.extend(owner_preferences)
    rendered_entries: list[str] = []
    for item in entries[:MAX_RECALL_ENTRIES]:
        text = (
            item.get("abstract")
            or item.get("overview")
            or item.get("content")
            or item.get("summary")
            or ""
        )
        compact = public_safe_compact_text(str(text), limit=RECALL_ENTRY_CHAR_LIMIT) or ""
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
    client: OpenVikingManagedTurnClient | None = None,
) -> dict[str, Any] | None:
    """Fail-open bounded pre-turn OpenViking recall for an opted-in managed turn."""
    setting = load_effective_openviking_managed_turn_setting(runtime_root)
    if setting.get("enabled") is not True or setting.get("auto_recall") is not True:
        return None
    ov_client = _build_client(runtime_root, client)
    if ov_client is None:
        return None
    timeout_sec = float(setting["recall_timeout_seconds"])
    deadline = time.monotonic() + timeout_sec
    try:
        namespace = ov_client.resolve_namespace(timeout_seconds=min(timeout_sec, 1.5))
        state_path = _epoch_state_path(
            runtime_root, goal_id=goal_id, agent_id=agent_id, epoch=epoch, namespace=namespace
        )
        state = _load_epoch_state(state_path)
        ov_session_id = (
            str(state["ov_session_id"])
            if state is not None and state.get("created") is True and state.get("ov_session_id")
            else None
        )
        owner_prefs = _load_owner_preferences(ov_client, namespace=namespace, deadline=deadline)
        entries: list[dict[str, Any]] = []
        clean_query = " ".join(str(query or "").split())[:600]
        rem = deadline - time.monotonic()
        if len(clean_query) >= MIN_QUERY_CHARS and rem > 0.15:
            entries = ov_client.search_context(
                clean_query,
                session_id=ov_session_id,
                score_threshold=float(setting["score_threshold"]),
                max_tokens=int(setting["recall_max_tokens"]),
                dedup_turns=int(setting["dedup_turns"]),
                timeout_seconds=rem,
            )
        prompt_block = _format_recall_block(owner_preferences=owner_prefs, entries=entries)
        return {
            "schema_version": "openviking_managed_turn_recall_v0",
            "status": "recalled" if prompt_block else "empty",
            "ov_session_id": ov_session_id,
            "owner_preference_count": len(owner_prefs),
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
    client: OpenVikingManagedTurnClient | None = None,
) -> dict[str, Any]:
    """Fail-open post-turn epoch session sync (profile/entities/events only; never raw traces)."""
    setting = load_effective_openviking_managed_turn_setting(runtime_root)
    if setting.get("enabled") is not True or setting.get("auto_sync") is not True:
        return {"schema_version": "openviking_managed_turn_sync_v0", "status": "disabled"}
    ov_client = _build_client(runtime_root, client)
    if ov_client is None:
        return {"schema_version": "openviking_managed_turn_sync_v0", "status": "unconfigured"}
    timeout_sec = float(setting["sync_timeout_seconds"])
    clean_inbound = public_safe_compact_text(inbound_summary, limit=800) or ""
    clean_outbound = public_safe_compact_text(outbound_summary, limit=1200) or ""
    if not clean_inbound and not clean_outbound:
        return {"schema_version": "openviking_managed_turn_sync_v0", "status": "empty"}
    try:
        namespace = ov_client.resolve_namespace(timeout_seconds=min(timeout_sec, 2.0))
        state_path = _epoch_state_path(
            runtime_root, goal_id=goal_id, agent_id=agent_id, epoch=epoch, namespace=namespace
        )
        state_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with exclusive_file_lock(state_path.with_suffix(".lock"), operation="openviking_managed_turn_sync"):
            state = _load_epoch_state(state_path)
            if state is None:
                ov_session_id = _stable_ov_session_id(
                    user_space=str(setting["user_space"]),
                    goal_id=goal_id,
                    agent_id=agent_id,
                    epoch=epoch,
                    namespace=namespace,
                )
                state = {
                    "schema_version": EPOCH_STATE_SCHEMA,
                    "goal_id": goal_id,
                    "agent_id": agent_id,
                    "epoch": epoch,
                    "namespace": namespace,
                    "ov_session_id": ov_session_id,
                    "created": False,
                    "synced_turn_keys": [],
                }
            ov_session_id = str(state["ov_session_id"])
            synced_keys = [str(k) for k in state.get("synced_turn_keys") or [] if isinstance(k, str)]
            already_synced = bool(turn_key) and turn_key in synced_keys
            if state.get("created") is not True:
                ov_client.create_session(
                    ov_session_id,
                    memory_types=OV_MANAGED_TURN_MEMORY_TYPES,
                    timeout_seconds=timeout_sec,
                )
                state["created"] = True
            appended = 0
            if not already_synced:
                if clean_inbound:
                    ov_client.append_message(
                        ov_session_id,
                        role="user",
                        content=f"[goal={goal_id} agent={agent_id}] {clean_inbound}",
                        timeout_seconds=timeout_sec,
                    )
                    appended += 1
                if clean_outbound:
                    ov_client.append_message(
                        ov_session_id,
                        role="assistant",
                        content=clean_outbound,
                        timeout_seconds=timeout_sec,
                    )
                    appended += 1
                if turn_key:
                    synced_keys.append(turn_key)
                    if len(synced_keys) > SYNCED_TURN_HISTORY_LIMIT:
                        synced_keys = synced_keys[-SYNCED_TURN_HISTORY_LIMIT:]
                    state["synced_turn_keys"] = synced_keys
            committed = False
            if compacted and setting.get("commit_on_compaction") is True:
                ov_client.commit_session(ov_session_id, final=True, timeout_seconds=timeout_sec)
                committed = True
            state["updated_at"] = datetime.now(timezone.utc).isoformat()
            write_private_json_atomic(state_path, state)
            return {
                "schema_version": "openviking_managed_turn_sync_v0",
                "status": "deduped" if already_synced and not committed else "synced",
                "ov_session_id": ov_session_id,
                "appended": appended,
                "committed": committed,
                "external_writes_performed": bool(appended > 0 or committed),
                "memory_types": list(OV_MANAGED_TURN_MEMORY_TYPES),
            }
    except (OpenVikingTransportError, OSError, ValueError):
        return {"schema_version": "openviking_managed_turn_sync_v0", "status": "unavailable"}


__all__ = [
    "OV_MANAGED_TURN_MEMORY_TYPES",
    "clear_managed_turn_memory_cache",
    "recall_managed_turn_memory",
    "scrub_openviking_environment",
    "sync_managed_turn_memory",
]
