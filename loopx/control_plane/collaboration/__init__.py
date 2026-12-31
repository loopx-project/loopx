"""Provider-neutral collaboration contracts owned by the typed control plane."""

from __future__ import annotations

from typing import Any, cast


def conversation_trigger(mode: str | None = None, **evidence: bool) -> dict[str, Any]:
    from ..effect_runtime import EffectRuntimeRejected, effect_runtime_result

    try:
        return cast(dict[str, Any], effect_runtime_result("collaboration.conversation.trigger", {
            "mode": mode, **evidence,
        }))
    except EffectRuntimeRejected as exc:
        raise ValueError(str(exc)) from exc


def conversation_bot_loop_guard(
    *,
    state: dict[str, Any] | None,
    sender_kind: str,
    message_id: str,
    now: str,
    recipient_key: str | None = None,
    event_at: str | None = None,
    historical: bool = False,
    turn_trigger: str | None = None,
    max_bot_hops: int | None = None,
    hop_window_seconds: int | None = None,
    cooldown_seconds: int | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "state": state,
        "sender_kind": sender_kind,
        "message_id": message_id,
        "now": now,
        "historical": historical,
    }
    if recipient_key is not None:
        payload["recipient_key"] = recipient_key
    if event_at is not None:
        payload["event_at"] = event_at
    if turn_trigger is not None:
        payload["turn_trigger"] = turn_trigger
    if max_bot_hops is not None:
        payload["max_bot_hops"] = max_bot_hops
    if hop_window_seconds is not None:
        payload["hop_window_seconds"] = hop_window_seconds
    if cooldown_seconds is not None:
        payload["cooldown_seconds"] = cooldown_seconds
    from ..effect_runtime import EffectRuntimeRejected, effect_runtime_result

    try:
        return cast(
            dict[str, Any],
            effect_runtime_result("collaboration.conversation.bot_loop_guard", payload),
        )
    except EffectRuntimeRejected as exc:
        raise ValueError(str(exc)) from exc


def conversation_scope(session: dict[str, Any], *, origin: str | None = None) -> dict[str, Any]:
    # Core distinguishes an absent legacy Goal field from an explicit project null.
    from ..effect_runtime import effect_runtime_result

    return cast(dict[str, Any], effect_runtime_result("collaboration.conversation.scope", {
        **{key: session[key] for key in (
            "channel_id", "goal_id", "project_context", "steward_context", "managed_agent_id", "session_mode",
        ) if key in session},
        **({"origin": origin} if origin is not None else {}),
    }))


def conversation_reply_context(route: dict[str, Any]) -> dict[str, Any]:
    from ..effect_runtime import effect_runtime_result

    return cast(
        dict[str, Any],
        effect_runtime_result(
            "collaboration.conversation.reply_context",
            {
                "message_id": route.get("message_id"),
                "parent_id": route.get("parent_id"),
                "conversation_id": route.get("source_conversation_id"),
                "reply_context": route.get("reply_context"),
                "root_id": route.get("root_id"),
                "thread_id": route.get("thread_id"),
                "thread_context": route.get("thread_context"),
            },
        ),
    )
