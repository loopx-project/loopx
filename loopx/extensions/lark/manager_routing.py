"""Addressed machine-manager conversations, including group-root messages."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from enum import Enum
from typing import Any
from pathlib import Path

from ...control_plane.collaboration import conversation_trigger
from ...chat_manager import (
    manager_channel,
    manager_connection_executor_endpoint,
    manager_executor_endpoint_default,
    steward_machine_defaults,
)
from ..external_connector_runtime import project_external_connector_status
from .goal_channel_contracts import bindings_for_goal
from .goal_channel_targets import goal_channel_target_for_name
from .goal_channel_transport import (
    CHAT_ID_PATTERN,
    MESSAGE_ID_PATTERN,
    lark_provider_mention_identities,
)
from .goal_topic_routing import (
    CaptureScope,
    IngressMode,
    decide_worker_topic_event,
    is_event_addressed_to_bot,
    topic_roots_for_target,
)


class ManagerAuthorityMode(str, Enum):
    """The only authority states a manager route may enter."""

    CONTEXT_ONLY = "context_only"
    TURN_AUTHORIZED = "turn_authorized"


def manager_turn_executor(runtime_controller: Any) -> str:
    """Resolve the manager executor from this machine's current selection."""

    return manager_executor_endpoint_default(
        machine_defaults=steward_machine_defaults(runtime_controller)
    )


def manager_session_requires_executor_rebind(
    session: Mapping[str, Any] | None,
    *,
    expected_channel: str,
    agent_id: str,
) -> bool:
    """Identify a live manager Session left on the machine's old executor."""

    return bool(
        session is not None
        and session.get("channel_id") == expected_channel
        and session.get("agent_id") != agent_id
        and session.get("status") != "closed"
    )


def parse_manager_authority_mode(value: object) -> ManagerAuthorityMode | None:
    """Parse a persisted route mode without coercing unknown values."""

    if not isinstance(value, str):
        return None
    try:
        return ManagerAuthorityMode(value)
    except ValueError:
        return None


def invalid_manager_authority_result(
    route: Mapping[str, Any], *, inbox_config_ref: str
) -> dict[str, Any]:
    return {
        "ok": False,
        "status": "invalid_manager_authority_mode",
        "goal_id": route["goal_id"],
        "inbox_config_ref": inbox_config_ref,
        "turn_authorized": False,
        "model_invoked": False,
        "external_write_performed": False,
        "source_acknowledged": False,
    }


def unavailable_manager_context_result(
    route: Mapping[str, Any], *, inbox_config_ref: str
) -> dict[str, Any]:
    return {
        "ok": False,
        "status": "context_materials_unavailable",
        "goal_id": route["goal_id"],
        "inbox_config_ref": inbox_config_ref,
        "source_acknowledged": False,
    }


def has_manager_binding(payloads: Mapping[str, Any], target_ref: str) -> bool:
    return any(
        item.get("enabled") is True
        and item.get("target_ref") == target_ref
        and isinstance((routing := item.get("routing")), Mapping)
        and routing.get("conversation_kind") == "manager"
        for goal_id, payload in payloads.items()
        if isinstance(payload, Mapping)
        for item in bindings_for_goal(payload, str(goal_id))
    )


def _identity_tokens(identity: Mapping[str, Any]) -> set[str]:
    return {
        value
        for value in (
            str(identity.get("bot_app_id") or "").strip(),
            str(identity.get("bot_open_id") or "").strip(),
        )
        if value
    }


def _is_provider_mention_for_identity(
    event: Mapping[str, Any],
    identity: Mapping[str, Any],
) -> bool:
    """Match a peer worker mention using provider-verified mention IDs only."""

    mentions = event.get("mentions")
    expected_ids = _identity_tokens(identity)
    if not expected_ids or not isinstance(mentions, list) or not mentions:
        return False
    return any(
        isinstance(item, Mapping)
        and bool(lark_provider_mention_identities(item).intersection(expected_ids))
        for item in mentions
    )


def _scoped_target_bindings(
    binding_payloads: Mapping[str, Any],
    *,
    target_ref: str,
) -> dict[str, dict[str, Any]]:
    """Build a binding payload view limited to enabled non-manager bindings for target_ref."""

    scoped: dict[str, dict[str, Any]] = {}
    for goal_id, payload in binding_payloads.items():
        if not isinstance(payload, Mapping):
            continue
        matched: dict[str, Any] = {}
        for index, binding in enumerate(bindings_for_goal(payload, str(goal_id))):
            if (
                binding.get("enabled") is not True
                or str(binding.get("target_ref") or "") != target_ref
            ):
                continue
            raw_routing = binding.get("routing")
            routing = raw_routing if isinstance(raw_routing, Mapping) else {}
            if routing.get("conversation_kind") == "manager":
                continue
            conn_id = str(binding.get("connection_id") or f"conn_{index}")
            matched[conn_id] = binding
        if matched:
            scoped[str(goal_id)] = {
                "schema_version": str(
                    payload.get("schema_version") or "loopx_goal_channel_binding_v0"
                ),
                "bindings": {
                    str(goal_id): {
                        "schema_version": "loopx_goal_channel_connection_set_v0",
                        "connections": matched,
                    }
                },
            }
    return scoped


def _executable_group_worker_identities(
    *,
    target_payload: Mapping[str, Any],
    binding_payloads: Mapping[str, Any],
    event: Mapping[str, Any],
    chat_id: str,
    manager_target_ref: str = "",
    manager_identity: Mapping[str, Any] | None = None,
    exclude_profile: str = "",
) -> list[Mapping[str, Any]]:
    """Collect identities of enabled group Workers that actually route this event."""

    manager_tokens = _identity_tokens(manager_identity or {})
    workers: list[Mapping[str, Any]] = []
    candidate_targets: list[tuple[str, Mapping[str, Any]]] = []
    seen_targets: set[str] = {manager_target_ref} if manager_target_ref else set()
    for goal_id, payload in binding_payloads.items():
        if not isinstance(payload, Mapping):
            continue
        for binding in bindings_for_goal(payload, str(goal_id)):
            if binding.get("enabled") is not True:
                continue
            target_ref = str(binding.get("target_ref") or "")
            if not target_ref or target_ref in seen_targets:
                continue
            raw_routing = binding.get("routing")
            routing = raw_routing if isinstance(raw_routing, Mapping) else {}
            if routing.get("conversation_kind") == "manager":
                seen_targets.add(target_ref)
                continue
            target = goal_channel_target_for_name(target_payload, target_ref)
            if not isinstance(target, Mapping) or target.get("enabled") is not True:
                continue
            channel = target.get("channel")
            if not isinstance(channel, Mapping) or channel.get("chat_id") != chat_id:
                continue
            identity = target.get("identity")
            if not isinstance(identity, Mapping):
                continue
            if exclude_profile and str(identity.get("sender_profile") or "").strip() == exclude_profile:
                continue
            tokens = _identity_tokens(identity)
            if manager_tokens and tokens.intersection(manager_tokens):
                continue
            seen_targets.add(target_ref)
            candidate_targets.append((target_ref, identity))

    root_id = str(event.get("root_id") or "")
    parent_id = str(event.get("parent_id") or "")
    thread_id = str(event.get("thread_id") or "").strip()
    for target_ref, identity in candidate_targets:
        if has_manager_binding(binding_payloads, target_ref):
            continue
        worker_bindings = _scoped_target_bindings(binding_payloads, target_ref=target_ref)
        if not worker_bindings:
            continue
        worker_event = dict(event)
        if not MESSAGE_ID_PATTERN.fullmatch(root_id):
            if MESSAGE_ID_PATTERN.fullmatch(parent_id):
                worker_event["root_id"] = parent_id
            elif thread_id and not any(
                (conn.get("routing") or {}).get("capture_scope") == CaptureScope.CONFIGURED_CHAT_ALL.value
                or (conn.get("routing") or {}).get("incoming_mode") == "all"
                for goal_id_key, payload_val in worker_bindings.items()
                for conn in bindings_for_goal(payload_val, goal_id_key)
            ):
                continue
            else:
                candidate_roots = topic_roots_for_target(worker_bindings, target_ref=target_ref)
                if len(candidate_roots) != 1:
                    continue
                worker_event["root_id"] = candidate_roots[0]
        decision = decide_worker_topic_event(
            target_payload=target_payload,
            binding_payloads=worker_bindings,
            event=worker_event,
            require_enabled_target=True,
        )
        route = decision.get("route")
        if (
            decision.get("matched") is True
            and isinstance(route, Mapping)
            and route.get("ingress_mode") != IngressMode.ASYNC_INBOX.value
            and (
                route.get("ingress_mode") == IngressMode.DIRECT_SESSION.value
                or bool(str(route.get("session_id") or "").strip())
            )
        ):
            workers.append(identity)
    return workers


def _group_worker_identities(
    *,
    target_payload: Mapping[str, Any],
    binding_payloads: Mapping[str, Any],
    event: Mapping[str, Any],
    chat_id: str,
    manager_target_ref: str,
    manager_identity: Mapping[str, Any],
    peer_worker_identities: Sequence[Mapping[str, Any]] | None = None,
) -> list[Mapping[str, Any]]:
    """Collect non-manager bot identities that can execute this group event."""

    manager_tokens = _identity_tokens(manager_identity)
    workers = _executable_group_worker_identities(
        target_payload=target_payload,
        binding_payloads=binding_payloads,
        event=event,
        chat_id=chat_id,
        manager_target_ref=manager_target_ref,
        manager_identity=manager_identity,
    )
    for candidate in peer_worker_identities or ():
        if not isinstance(candidate, Mapping):
            continue
        tokens = _identity_tokens(candidate)
        if manager_tokens and tokens.intersection(manager_tokens):
            continue
        if not tokens and not (
            str(candidate.get("bot_display_name") or "").strip()
            or str(candidate.get("sender_profile") or "").strip()
        ):
            continue
        workers.append(candidate)
    return workers


def canonical_topic_event(event: Mapping[str, object]) -> dict[str, object]:
    """Normalize one provider topic event for Goal inbox persistence."""

    def text_field(key: str) -> str:
        value = event.get(key)
        return value if isinstance(value, str) else ""

    return {
        "schema_version": "lark_event_inbox_event_v0",
        "event_id": str(event.get("event_id") or event.get("message_id") or ""),
        **{
            key: text_field(key)
            for key in (
                "message_id", "create_time", "content", "sender_type",
                "sender_id", "chat_type", "chat_mode", "root_id", "thread_id", "parent_id",
            )
        },
        "thread_context": event.get("thread_context"),
        "mentions": event.get("mentions") if isinstance(event.get("mentions"), list) else [],
        "reply_context_verified": event.get("reply_context_verified") is True,
        "reply_to_bot": event.get("reply_to_bot") is True,
        "reply_context": event.get("reply_context"),
    }


def _native_group_worker_eligible(
    raw_config: Mapping[str, Any],
    *,
    event: Mapping[str, Any] | None,
) -> bool:
    from .conversation_identity import identity_ref, lark_private_source

    if raw_config.get("audience") != "group" or raw_config.get("enabled") is False or event is None:
        return False
    raw_groups = raw_config.get("group_refs")
    if not isinstance(raw_groups, (list, tuple, set)):
        return False
    granted_groups = {str(ref).strip() for ref in raw_groups if str(ref).strip()}
    if not granted_groups:
        return False
    provider_ref = str(raw_config.get("provider_ref") or "").strip()
    bot_app_id = str(raw_config.get("bot_app_id") or "").strip()
    if not provider_ref:
        if not bot_app_id:
            return False
        provider_ref = identity_ref(bot_app_id)
    elif bot_app_id and identity_ref(bot_app_id) != provider_ref:
        return False
    try:
        source = lark_private_source(provider_ref=provider_ref, event=event)
    except ValueError:
        return False
    return (
        event.get("chat_type") == "group"
        and source.get("group_human_message") is True
        and str(source.get("group_ref") or "") in granted_groups
    )


def group_peer_worker_identities(
    snapshot: Mapping[str, Any],
    *,
    profile: str = "",
    event: Mapping[str, Any] | None = None,
) -> list[dict[str, str]]:
    """Collect active group worker identities that can handle the current event."""

    peers: list[dict[str, str]] = []
    raw_profiles = snapshot.get("private_profiles")
    if isinstance(raw_profiles, Mapping):
        for peer_profile, raw_config in raw_profiles.items():
            if str(peer_profile) == profile or not isinstance(raw_config, Mapping):
                continue
            if not _native_group_worker_eligible(raw_config, event=event):
                continue
            entry: dict[str, str] = {"sender_profile": str(peer_profile)}
            for key in ("bot_app_id", "bot_open_id", "bot_display_name"):
                value = str(raw_config.get(key) or "").strip()
                if value:
                    entry[key] = value
            peers.append(entry)
    if event is not None:
        chat_id = str(event.get("chat_id") or "")
        target_payload = snapshot.get("target_payload")
        binding_payloads = snapshot.get("binding_payloads")
        if (
            CHAT_ID_PATTERN.fullmatch(chat_id)
            and isinstance(target_payload, Mapping)
            and isinstance(binding_payloads, Mapping)
        ):
            for identity in _executable_group_worker_identities(
                target_payload=target_payload,
                binding_payloads=binding_payloads,
                event=event,
                chat_id=chat_id,
                exclude_profile=profile,
            ):
                peers.append(
                    {
                        str(k): str(v)
                        for k, v in identity.items()
                        if k in {"sender_profile", "bot_app_id", "bot_open_id", "bot_display_name"}
                        and str(v or "").strip()
                    }
                )
    return peers


def decide_manager_event(
    *,
    target_payload: Mapping[str, Any],
    binding_payloads: Mapping[str, Any],
    event: Mapping[str, Any],
    runtime_root: str | Path | None = None,
    peer_worker_identities: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, Any] | None:
    """A manager receives addressed messages; exact worker Topics keep priority.

    The route carries the executor this machine selected for its manager
    channel rather than the one the connection recorded when it was created, so
    a machine that changes its steward executor does not keep answering on the
    endpoint that happened to be the default on the day of the connection.
    """
    chat_id, message_id = (
        str(event.get("chat_id") or ""),
        str(event.get("message_id") or ""),
    )
    if not CHAT_ID_PATTERN.fullmatch(chat_id) or not MESSAGE_ID_PATTERN.fullmatch(
        message_id
    ):
        return None
    root = str(event.get("root_id") or "")
    candidates = []
    for goal_id, payload in binding_payloads.items():
        for binding in bindings_for_goal(payload, goal_id):
            if binding.get("enabled") is not True:
                continue
            target = (
                goal_channel_target_for_name(
                    target_payload, str(binding.get("target_ref") or "")
                )
                or {}
            )
            if (target.get("channel") or {}).get("chat_id") != chat_id:
                continue
            raw_routing = binding.get("routing")
            routing = raw_routing if isinstance(raw_routing, Mapping) else {}
            raw_topic = binding.get("topic")
            b_topic = raw_topic if isinstance(raw_topic, Mapping) else {}
            raw_channel = binding.get("channel")
            b_channel = raw_channel if isinstance(raw_channel, Mapping) else {}
            topic_root = str(
                b_topic.get("root_message_id")
                or b_channel.get("pinned_message_id")
                or ""
            )
            if routing.get("conversation_kind") != "manager":
                if target.get("enabled") is True and root and root == topic_root:
                    return None
                continue
            candidates.append((goal_id, binding, target, routing, topic_root))
    if not candidates:
        return None

    def ignored(reason: str) -> dict[str, Any]:
        return {"matched": False, "reason": reason, "route": None}

    if len(candidates) != 1:
        return ignored("route_ambiguous")
    goal_id, binding, target, routing, topic_root = candidates[0]
    identity = target.get("identity") or {}
    if str(event.get("sender_id") or "") in {
        str(identity.get("bot_open_id") or "__unset__"),
        str(identity.get("bot_app_id") or "__unset__"),
    }:
        return ignored("self_message")
    connector = binding.get("connector")
    if not _valid_manager_binding(goal_id, binding, routing):
        return ignored("invalid_routing_state")
    worker_identities = _group_worker_identities(
        target_payload=target_payload,
        binding_payloads=binding_payloads,
        event=event,
        chat_id=chat_id,
        manager_target_ref=str(binding.get("target_ref") or ""),
        manager_identity=identity,
        peer_worker_identities=peer_worker_identities,
    )
    co_addressed_worker = any(
        _is_provider_mention_for_identity(event, worker_identity)
        for worker_identity in worker_identities
    )
    from .bot_loop_guard import classify_lark_event_sender

    profile = str(identity.get("sender_profile") or "default")
    sender_kind = classify_lark_event_sender(event)
    raw_trigger = routing.get("turn_trigger")
    try:
        trigger = conversation_trigger(
            raw_trigger if raw_trigger is None or isinstance(raw_trigger, str) else str(raw_trigger),
            addressed=is_event_addressed_to_bot(event, identity),
            bot_message=sender_kind == "bot",
            human=sender_kind == "human",
            historical=event.get("historical_context_only") is True,
            co_addressed_worker=co_addressed_worker,
        )
    except ValueError:
        return ignored("invalid_routing_state")
    turn_authorized = trigger["authorized"]
    executor_endpoint_id, executor_endpoint_source = (
        manager_connection_executor_endpoint(runtime_root)
    )
    return {
        "matched": True,
        "reason": "matched" if turn_authorized else "context_only",
        "route": {
            "goal_id": goal_id,
            "connection_id": binding["connection_id"],
            "agent_id": binding["agent_id"],
            "session_id": binding["session_id"],
            "conversation_kind": "manager",
            "executor_endpoint_id": executor_endpoint_id,
            "executor_endpoint_source": executor_endpoint_source,
            "manager_channel_id": manager_channel(
                provider="lark", audience=f"{profile}\0{chat_id}"
            ),
            "app_ref": profile,
            "target_ref": binding["target_ref"],
            "message_id": message_id,
            "event_id": str(event.get("event_id") or message_id),
            "topic_root_message_id": topic_root,
            # Provider evidence is adapted to the shared conversation rule.
            # Capture is not admission; the explicit trigger selects live input.
            "turn_trigger": trigger["mode"],
            "trigger_reason": trigger["reason"],
            "capture_scope": "configured_chat_all",
            "authority_mode": (
                ManagerAuthorityMode.TURN_AUTHORIZED.value
                if turn_authorized
                else ManagerAuthorityMode.CONTEXT_ONLY.value
            ),
            "ingress_mode": "session_queue",
            "reply_mode": "topic_reply",
            "connector": dict(connector) if isinstance(connector, Mapping) else {},
        },
    }


def _valid_manager_binding(goal_id, binding, routing) -> bool:
    connector = binding.get("connector")
    try:
        status = project_external_connector_status(connector)
        return bool(
            routing.get("ingress_mode") == "session_queue"
            and binding.get("session_id")
            and status["goal_ref"] == goal_id
            and status["agent_ref"] == binding.get("agent_id")
            and status["ingress_policy"] == "session_queue"
            and connector.get("session_ref") == binding.get("session_id")
        )
    except (TypeError, ValueError, AttributeError):
        return False


def authorized_manager_goal_ids(
    snapshot: Mapping[str, Any],
    session: Mapping[str, Any],
    *,
    runtime_root: Path | None = None,
    registry_path: Path | None = None,
    executor_runtime_root: Path | None = None,
) -> list[str]:
    """Resolve current external read authority.

    Evidence policy and machine executor settings may live under different roots
    when Chat storage is overridden, so callers can bind each authority explicitly.
    """
    executor_root = (
        runtime_root if executor_runtime_root is None else executor_runtime_root
    )
    candidates = []
    targets = snapshot.get("target_payload") or {}
    for goal_id, payload in (snapshot.get("binding_payloads") or {}).items():
        for binding in bindings_for_goal(payload, goal_id):
            raw_routing = binding.get("routing")
            routing = raw_routing if isinstance(raw_routing, Mapping) else {}
            if (
                binding.get("enabled") is not True
                or routing.get("conversation_kind") != "manager"
            ):
                continue
            target = (
                goal_channel_target_for_name(
                    targets, str(binding.get("target_ref") or "")
                )
                or {}
            )
            if target.get("enabled") is not True:
                continue
            profile = str(
                (target.get("identity") or {}).get("sender_profile") or "default"
            )
            chat_id = str((target.get("channel") or {}).get("chat_id") or "")
            channel = manager_channel(provider="lark", audience=f"{profile}\0{chat_id}")
            if channel != session.get("channel_id") or not CHAT_ID_PATTERN.fullmatch(
                chat_id
            ):
                continue
            candidates.append((goal_id, binding, routing))
    if len(candidates) != 1:
        return []
    goal_id, binding, routing = candidates[0]
    if (
        binding.get("session_id") != session.get("session_id")
        or manager_connection_executor_endpoint(executor_root)[0]
        != session.get("agent_id")
        or not _valid_manager_binding(goal_id, binding, routing)
    ):
        return []
    if runtime_root is not None:
        from ...capabilities.manager_context import evidence_goal_scope
        grant = evidence_goal_scope(runtime_root, str(session.get("channel_id") or ""), registry_path=registry_path)
        if grant is not None:
            return grant
    return [goal_id]
