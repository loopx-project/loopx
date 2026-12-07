"""Resolve an incoming Lark listener profile and shared group source ownership."""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Iterator, Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path

from .goal_channel_contracts import bindings_for_goal
from .goal_channel_targets import goal_channel_target_for_name
from .goal_topic_routing import CaptureScope
from .identity_shapes import (
    LARK_CHAT_ID_PATTERN as CHAT_ID_PATTERN,
    LARK_MESSAGE_ID_PATTERN as MESSAGE_ID_PATTERN,
)
from .manager_routing import _is_provider_mention_for_identity, has_manager_binding
from .private_json import write_private_json_atomic

SOURCE_HANDLING_SCHEMA_VERSION = "lark_goal_topic_source_handling_v0"


def _as_mapping(value: object) -> Mapping[str, object]:
    return value if isinstance(value, Mapping) else {}


def _str_field(mapping: Mapping[str, object], key: str, default: str = "") -> str:
    return str(mapping.get(key) or default)


def _iter_enabled_bindings(
    binding_payloads: Mapping[str, object],
) -> Iterator[tuple[str, Mapping[str, object], Mapping[str, object]]]:
    for goal_id, payload in binding_payloads.items():
        if not isinstance(payload, Mapping):
            continue
        for binding in bindings_for_goal(payload, str(goal_id)):
            if binding.get("enabled") is True:
                yield str(goal_id), payload, binding


def _active_group_profile_configs(snapshot: Mapping[str, object]) -> dict[str, dict[str, str]]:
    target_payload = _as_mapping(snapshot.get("target_payload"))
    binding_payloads = _as_mapping(snapshot.get("binding_payloads"))
    profiles: dict[str, dict[str, str]] = {}
    for _goal_id, _payload, binding in _iter_enabled_bindings(binding_payloads):
        target = goal_channel_target_for_name(target_payload, _str_field(binding, "target_ref"))
        if target is None or target.get("enabled") is not True:
            continue
        identity = _as_mapping(target.get("identity"))
        profile = _str_field(identity, "sender_profile").strip()
        if profile:
            profiles.setdefault(
                profile,
                {
                    "cli_bin": _str_field(identity, "cli_bin", "lark-cli"),
                    "bot_app_id": _str_field(identity, "bot_app_id"),
                },
            )
    return profiles


def _active_profile_configs(snapshot: Mapping[str, object]) -> dict[str, dict[str, object]]:
    from .conversation_identity import identity_ref

    profiles: dict[str, dict[str, object]] = {
        k: dict(v) for k, v in _active_group_profile_configs(snapshot).items()
    }
    for profile, raw_config in _as_mapping(snapshot.get("private_profiles")).items():
        config = dict(raw_config) if isinstance(raw_config, Mapping) else {}
        if profile in profiles:
            stored_app_id = profiles[profile].get("bot_app_id")
            app_id = stored_app_id or config.get("bot_app_id")
            if (
                config.get("audience", "owner") != "owner"
                or not app_id
                or identity_ref(str(app_id)) != config.get("provider_ref")
            ):
                raise ValueError("shared listener requires the same verified App and separate audiences")
            profiles[str(profile)] = {**profiles[profile], **config}
            if not stored_app_id:
                # Keep the pre-upgrade group lease until its original owner
                # exits. Verified private discovery supplies identity, not a
                # reason to start a second consumer under a new App key.
                profiles[str(profile)]["consumer_ref"] = hashlib.sha256(str(profile).encode("utf-8")).hexdigest()[:32]
        else:
            profiles[str(profile)] = config
    return profiles


def _native_profile_event(snapshot: Mapping[str, object], profile: str, event: Mapping[str, object]) -> bool:
    """Select a transport lane only; its original owner still admits the input.

    An owner-private binding may share one consumer with legacy group routes.
    A private rejection never falls through to a group authority or vice versa.
    """
    config = _as_mapping(snapshot.get("private_profiles")).get(profile)
    return isinstance(config, Mapping) and not (
        config.get("audience", "owner") == "owner"
        and event.get("chat_type") == "group"
        and profile in _active_group_profile_configs(snapshot)
    )


def _target_for_profile_chat(
    target_payload: Mapping[str, object],
    *,
    profile: str,
    chat_id: str,
    bot_app_id: str = "",
    active_target_refs: set[str] | None = None,
    root_id: str = "",
    binding_payloads: Mapping[str, object] | None = None,
) -> tuple[str, Mapping[str, object]] | None:
    targets = _as_mapping(target_payload.get("targets"))
    candidates: list[tuple[str, Mapping[str, object]]] = []
    for target_ref, target in targets.items():
        if active_target_refs is not None and str(target_ref) not in active_target_refs:
            continue
        if not isinstance(target, Mapping) or target.get("enabled") is not True:
            continue
        channel = _as_mapping(target.get("channel"))
        identity = _as_mapping(target.get("identity"))
        same_app = bool(bot_app_id) and _str_field(identity, "bot_app_id") == bot_app_id
        if _str_field(channel, "chat_id") == chat_id and (
            same_app or _str_field(identity, "sender_profile") == profile
        ):
            candidates.append((str(target_ref), target))
    if len(candidates) == 1:
        return candidates[0]
    bindings = _as_mapping(binding_payloads)
    if root_id:
        rooted = [c for c in candidates if root_id in _topic_roots_for_target(bindings, target_ref=c[0])]
        if len(rooted) == 1:
            return rooted[0]
        if rooted:
            return None
    managers = [c for c in candidates if has_manager_binding(bindings, c[0])]
    return managers[0] if len(managers) == 1 else None


def _topic_roots_for_target(binding_payloads: Mapping[str, object], *, target_ref: str) -> list[str]:
    roots: list[str] = []
    for goal_id, payload in binding_payloads.items():
        if isinstance(payload, Mapping):
            roots.extend(_topic_roots_for_bindings(bindings_for_goal(payload, str(goal_id)), target_ref=target_ref))
    return roots


def _topic_roots_for_bindings(
    bindings: Sequence[Mapping[str, object]], *, target_ref: str
) -> list[str]:
    roots: list[str] = []
    for binding in bindings:
        if binding.get("enabled") is not True or _str_field(binding, "target_ref") != target_ref:
            continue
        root_id = str(
            _as_mapping(binding.get("topic")).get("root_message_id")
            or _as_mapping(binding.get("channel")).get("pinned_message_id")
            or ""
        )
        if MESSAGE_ID_PATTERN.fullmatch(root_id):
            roots.append(root_id)
    return roots


def _has_chat_all_binding(binding_payloads: Mapping[str, object], *, target_ref: str) -> bool:
    for _goal_id, _payload, binding in _iter_enabled_bindings(binding_payloads):
        if _str_field(binding, "target_ref") != target_ref:
            continue
        routing = _as_mapping(binding.get("routing"))
        if (
            routing.get("capture_scope") == CaptureScope.CONFIGURED_CHAT_ALL.value
            or routing.get("incoming_mode") == "all"
        ):
            return True
    return False


def _binding_payloads_for_target(
    binding_payloads: Mapping[str, object], *, target_ref: str
) -> dict[str, Mapping[str, object]]:
    return {
        goal_id: payload
        for goal_id, payload, binding in _iter_enabled_bindings(binding_payloads)
        if _str_field(binding, "target_ref") == target_ref
    }


def _profile_event_route(
    *,
    profile: str,
    snapshot: Mapping[str, object],
    event: Mapping[str, object],
) -> tuple[
    tuple[Mapping[str, object], dict[str, Mapping[str, object]], dict[str, object]] | None, str
]:
    """Select the existing profile/target/Topic scope; never grant turn authority."""

    profile_config = _active_profile_configs(snapshot).get(profile)
    if profile_config is None:
        return None, "inactive"
    target_payload = _as_mapping(snapshot.get("target_payload"))
    binding_payloads = _as_mapping(snapshot.get("binding_payloads"))
    active_target_refs = {
        _str_field(binding, "target_ref") for _, _, binding in _iter_enabled_bindings(binding_payloads)
    }
    target_match = _target_for_profile_chat(
        target_payload,
        profile=profile,
        chat_id=_str_field(event, "chat_id"),
        bot_app_id=str(profile_config.get("bot_app_id") or ""),
        active_target_refs=active_target_refs,
        root_id=_str_field(event, "root_id"),
        binding_payloads=binding_payloads,
    )
    if target_match is None:
        return None, "target_unmatched"
    target_ref, target = target_match
    routed_event = dict(event)
    root_id = _str_field(routed_event, "root_id")
    parent_id = _str_field(routed_event, "parent_id")
    thread_id = _str_field(routed_event, "thread_id").strip()
    if not MESSAGE_ID_PATTERN.fullmatch(root_id) and not has_manager_binding(binding_payloads, target_ref):
        if MESSAGE_ID_PATTERN.fullmatch(parent_id):
            routed_event["root_id"] = parent_id
        elif thread_id and not _has_chat_all_binding(binding_payloads, target_ref=target_ref):
            return None, "topic_context_missing"
        else:
            candidate_roots = _topic_roots_for_target(binding_payloads, target_ref=target_ref)
            if len(candidate_roots) > 1:
                return None, "topic_context_ambiguous"
            if not candidate_roots:
                return None, "topic_context_missing"
            routed_event["root_id"] = candidate_roots[0]
    # A Goal may own connections for several Apps in the same chat.
    scoped_targets = {**target_payload, "targets": {target_ref: target}}
    return (scoped_targets, _binding_payloads_for_target(binding_payloads, target_ref=target_ref), routed_event), "matched"


def _source_handling_path(runtime_root: Path, *, chat_id: str, message_id: str) -> Path | None:
    if not (CHAT_ID_PATTERN.fullmatch(chat_id) and MESSAGE_ID_PATTERN.fullmatch(message_id)):
        return None
    digest = hashlib.sha256(f"{chat_id}\0{message_id}".encode("utf-8")).hexdigest()[:32]
    return runtime_root / ".loopx/state/lark-goal-topic-sources" / f"{digest}.json"


def load_source_handling(
    runtime_root: Path, *, chat_id: str, message_id: str
) -> dict[str, object] | None:
    """Read shared group source-handling ownership and verified reply receipts."""

    path = _source_handling_path(runtime_root, chat_id=chat_id, message_id=message_id)
    if path is None or not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if (
        not isinstance(payload, dict)
        or payload.get("schema_version") != SOURCE_HANDLING_SCHEMA_VERSION
        or payload.get("chat_id") != chat_id
        or payload.get("message_id") != message_id
    ):
        return None
    return payload


def _write_source_handling(path: Path, payload: Mapping[str, object]) -> dict[str, object]:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(path.parent, 0o700)
    stored = dict(payload)
    write_private_json_atomic(path, stored)
    return stored


def record_source_assignment(
    runtime_root: Path,
    *,
    chat_id: str,
    message_id: str,
    owner_kind: str,
    goal_id: str,
    target_ref: str,
) -> dict[str, object] | None:
    path = _source_handling_path(runtime_root, chat_id=chat_id, message_id=message_id)
    if path is None:
        return None
    existing = load_source_handling(runtime_root, chat_id=chat_id, message_id=message_id) or {
        "schema_version": SOURCE_HANDLING_SCHEMA_VERSION,
        "chat_id": chat_id,
        "message_id": message_id,
        "manager_completed": False,
        "completed_workers": [],
    }
    payload: dict[str, object] = {
        **existing,
        "assigned_owner": owner_kind,
        "assigned_goal_id": goal_id,
        "assigned_target_ref": target_ref,
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }
    return _write_source_handling(path, payload)


def record_source_completion(
    runtime_root: Path,
    *,
    chat_id: str,
    message_id: str,
    owner_kind: str,
    goal_id: str,
    target_ref: str,
    identity: Mapping[str, object],
) -> dict[str, object] | None:
    path = _source_handling_path(runtime_root, chat_id=chat_id, message_id=message_id)
    if path is None:
        return None
    existing = load_source_handling(runtime_root, chat_id=chat_id, message_id=message_id) or {
        "schema_version": SOURCE_HANDLING_SCHEMA_VERSION,
        "chat_id": chat_id,
        "message_id": message_id,
        "manager_completed": False,
        "completed_workers": [],
    }
    raw_workers = existing.get("completed_workers")
    completed_workers: list[dict[str, str]] = [
        {str(k): str(v) for k, v in item.items() if isinstance(v, str) and v}
        for item in (raw_workers if isinstance(raw_workers, list) else [])
        if isinstance(item, Mapping)
    ]
    manager_completed = existing.get("manager_completed") is True
    if owner_kind == "manager":
        manager_completed = True
    elif owner_kind == "worker":
        entry = {
            "goal_id": goal_id,
            "target_ref": target_ref,
            **{
                key: str(identity.get(key) or "").strip()
                for key in ("sender_profile", "bot_app_id", "bot_open_id", "bot_display_name")
                if str(identity.get(key) or "").strip()
            },
        }
        if entry not in completed_workers:
            completed_workers.append(entry)
    payload: dict[str, object] = {
        "schema_version": SOURCE_HANDLING_SCHEMA_VERSION,
        "chat_id": chat_id,
        "message_id": message_id,
        "assigned_owner": owner_kind,
        "assigned_goal_id": goal_id,
        "assigned_target_ref": target_ref,
        "manager_completed": manager_completed,
        "completed_workers": completed_workers,
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }
    return _write_source_handling(path, payload)


def completed_worker_co_addressed(
    source_state: Mapping[str, object] | None,
    *,
    event: Mapping[str, object],
    turn_trigger: str,
) -> bool:
    """Check whether a co-addressed Worker already completed this exact source."""

    if not isinstance(source_state, Mapping):
        return False
    raw_workers = source_state.get("completed_workers")
    if not isinstance(raw_workers, list) or not raw_workers:
        return False
    human_group = (
        turn_trigger == "human_messages"
        and event.get("sender_type") == "user"
        and bool(event.get("sender_id"))
    )
    return any(
        isinstance(worker_identity, Mapping)
        and (human_group or _is_provider_mention_for_identity(event, worker_identity))
        for worker_identity in raw_workers
    )
