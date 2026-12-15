"""Unified Turn Memory capability hooks shared by both `loopx quota` and `loopx turn`."""
from __future__ import annotations

from collections.abc import Mapping
import hashlib
from pathlib import Path
from typing import Any

from ...control_plane.capability_hooks import TurnContextHookRegistration
from ...control_plane.turn_driver.post_settlement import PostSettlementHookRegistration
from .contract import (
    TURN_MEMORY_CAPABILITY_ID,
    TURN_MEMORY_CONTEXT_MAX_BYTES,
    TurnMemoryProvider,
    TurnMemoryScope,
    resolve_turn_memory_provider,
)
from .policy import build_turn_memory_interaction


def _extract_turn_query(
    payload: Mapping[str, Any],
    decision: Mapping[str, Any] | None = None,
) -> str:
    parts: list[str] = []
    for source in (decision, payload):
        if not isinstance(source, Mapping):
            continue
        todo = source.get("selected_todo")
        if isinstance(todo, Mapping):
            for key in ("text", "title", "target_key"):
                val = str(todo.get(key) or "").strip()
                if val:
                    parts.append(val)
        for key in ("recommended_action", "active_state_next_action", "objective"):
            val = str(source.get(key) or "").strip()
            if val:
                parts.append(val)
        work = source.get("work_contract")
        if isinstance(work, Mapping):
            pa = str(work.get("primary_action") or "").strip()
            if pa:
                parts.append(pa)
        if not parts:
            route = source.get("route")
            ea = (
                str(route.get("effective_action") or "").strip()
                if isinstance(route, Mapping)
                else ""
            ) or str(source.get("effective_action") or "").strip()
            if ea:
                parts.append(ea)
    return " ".join(dict.fromkeys(parts))[:600]


def _resolve_turn_epoch(
    payload: Mapping[str, Any], *, goal_id: str, agent_id: str
) -> str:
    session = payload.get("session")
    if isinstance(session, Mapping):
        for key in ("native_session_id", "session_id", "epoch"):
            val = str(session.get(key) or "").strip()
            if val:
                return val
    return f"quota:{goal_id}:{agent_id}"


def turn_memory_context_registration(
    payload: Mapping[str, Any],
    *,
    runtime_root: Path | None,
    goal_id: str,
    agent_id: str,
    decision: Mapping[str, Any] | None = None,
    provider: TurnMemoryProvider | None = None,
) -> TurnContextHookRegistration:
    """Build a TurnContextHookRegistration shared by `loopx quota should-run` and `loopx turn`."""
    active_provider = (
        provider
        if provider is not None
        else resolve_turn_memory_provider(runtime_root, for_capture=False)
    )
    enabled = active_provider is not None and runtime_root is not None
    slot = (
        str(getattr(active_provider, "readback_slot", "") or "turn_memory")
        if active_provider is not None
        else "turn_memory"
    )

    def produce() -> Mapping[str, Any]:
        if not enabled or active_provider is None or runtime_root is None:
            return {"readback": {}, "context_fields": {}, "instructions": [], "result_fields": {}}
        epoch = _resolve_turn_epoch(payload, goal_id=goal_id, agent_id=agent_id)
        query = _extract_turn_query(payload, decision)
        scope = TurnMemoryScope(
            runtime_root=runtime_root,
            goal_id=goal_id,
            agent_id=agent_id,
            goal_shared=True,
        )
        recalled = active_provider.recall(scope, epoch=epoch, query=query)
        if not isinstance(recalled, Mapping):
            return {
                "readback": {
                    slot: {
                        "schema_version": "openviking_managed_turn_recall_v0"
                        if slot == "openviking_memory"
                        else "turn_memory_recall_v1",
                        "provider_id": active_provider.provider_id,
                        "status": "provider_unavailable",
                    }
                },
                "context_fields": {},
                "instructions": [],
                "result_fields": {},
            }
        prompt_block = str(recalled.get("prompt_block") or "")
        readback_summary = {
            "schema_version": recalled.get("schema_version") or "turn_memory_recall_v1",
            "provider_id": active_provider.provider_id,
            "status": recalled.get("status"),
            **({"ov_session_id": recalled.get("ov_session_id")} if "ov_session_id" in recalled else {}),
            **({"user_id": recalled.get("user_id")} if recalled.get("user_id") else {}),
            **({"memories_root": recalled.get("memories_root")} if recalled.get("memories_root") else {}),
            "owner_preference_count": recalled.get("owner_preference_count", 0),
            "shared_goal_count": recalled.get("shared_goal_count", 0),
            "entry_count": recalled.get("entry_count", 0),
            **({"advisory_recall": prompt_block.strip()} if prompt_block else {}),
        }
        has_bound_envelope = any(
            isinstance(payload.get(key), Mapping)
            for key in ("turn_envelope", "heartbeat_receipt", "work_contract")
        )
        context_fields: dict[str, Any] = {}
        if prompt_block and has_bound_envelope:
            context_fields[slot] = dict(readback_summary)
        return {
            "readback": {slot: readback_summary},
            "context_fields": context_fields,
            "instructions": [],
            "result_fields": {},
        }

    return TurnContextHookRegistration(
        hook_id="turn-memory.turn-context",
        capability_id=TURN_MEMORY_CAPABILITY_ID,
        readback_slots=(slot,) if enabled else (),
        producer=produce,
        max_result_bytes=TURN_MEMORY_CONTEXT_MAX_BYTES,
    )


def turn_memory_settlement_registration(
    payload: Mapping[str, Any],
    *,
    runtime_root: Path | None,
    goal_id: str,
    agent_id: str,
    provider: TurnMemoryProvider | None = None,
) -> PostSettlementHookRegistration | None:
    """Build a PostSettlementHookRegistration for managed `loopx turn` settlement capture."""
    active_provider = (
        provider
        if provider is not None
        else resolve_turn_memory_provider(runtime_root, for_capture=True)
    )
    if active_provider is None or runtime_root is None:
        return None

    def settle_callback(
        plan: Mapping[str, Any],
        result: Mapping[str, Any],
        _evidence: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        effective_plan = plan if isinstance(plan, Mapping) and plan else payload
        epoch = _resolve_turn_epoch(effective_plan, goal_id=goal_id, agent_id=agent_id)
        inbound = _extract_turn_query(effective_plan, None) or f"governed turn for goal {goal_id}"
        result_kind = str(result.get("result_kind") or "").strip()
        summary = str(result.get("summary") or "").strip()
        outbound = " ".join(
            part
            for part in (f"result_kind={result_kind}" if result_kind else "", summary)
            if part
        )
        tx = effective_plan.get("transaction")
        tx_key = str(tx.get("turn_key") or "") if isinstance(tx, Mapping) else ""
        turn_key = str(result.get("turn_key") or effective_plan.get("turn_key") or tx_key)
        interaction = build_turn_memory_interaction(
            turn_key=turn_key,
            epoch=epoch,
            surface="managed_turn",
            inbound_text=inbound,
            outbound_text=outbound,
            compacted=bool(result.get("compaction_observed") or result.get("compacted")),
        )
        scope = TurnMemoryScope(
            runtime_root=runtime_root,
            goal_id=goal_id,
            agent_id=agent_id,
            goal_shared=True,
        )
        return active_provider.capture(scope, interaction)

    hook_id = str(getattr(active_provider, "settlement_hook_id", "") or "turn-memory.settlement")
    return PostSettlementHookRegistration(
        hook_id,
        TURN_MEMORY_CAPABILITY_ID,
        settle_callback,
    )


def capture_quota_refresh_memory(
    *,
    runtime_root: Path | None,
    goal_id: str,
    agent_id: str,
    payload: Mapping[str, Any],
    classification: str = "",
    recommended_action: str = "",
    turn_instance_id: str = "",
    todo_id: str = "",
    provider: TurnMemoryProvider | None = None,
    external_sink_delivery_authorized: bool | None = None,
) -> dict[str, Any] | None:
    """Fail-open automatic capture after `loopx refresh-state` (plugin / `loopx quota` mode)."""
    if not goal_id or not agent_id or runtime_root is None:
        return None
    authorized = (
        external_sink_delivery_authorized
        if external_sink_delivery_authorized is not None
        else payload.get("external_sink_delivery_authorized")
    )
    if authorized is False:
        return None
    active_provider = (
        provider
        if provider is not None
        else resolve_turn_memory_provider(runtime_root, for_capture=True)
    )
    if active_provider is None:
        return None
    vision = payload.get("agent_vision") if isinstance(payload.get("agent_vision"), Mapping) else {}
    patch = vision.get("vision_patch") if isinstance(vision.get("vision_patch"), Mapping) else {}
    inbound_parts = [p for p in (todo_id, classification, recommended_action) if str(p or "").strip()]
    outbound_parts = [
        str(patch.get("acceptance_summary") or "").strip(),
        str(patch.get("last_patch_summary") or "").strip(),
        str(payload.get("summary") or "").strip(),
    ]
    inbound_text = " | ".join(str(p).strip() for p in inbound_parts if str(p).strip())
    outbound_text = " ".join(p for p in outbound_parts if p) or str(classification or "").strip()
    if not inbound_text and not outbound_text:
        return None
    si = payload.get("settlement_identity") if isinstance(payload.get("settlement_identity"), Mapping) else {}
    generated_at = str(payload.get("generated_at") or "").strip()
    turn_key = str(si.get("effect_id") or turn_instance_id or "").strip()
    if not turn_key:
        basis = f"refresh:{goal_id}:{agent_id}:{generated_at or classification}"
        turn_key = "quota_refresh:" + hashlib.sha256(basis.encode("utf-8")).hexdigest()[:20]
    interaction = build_turn_memory_interaction(
        turn_key=turn_key,
        epoch=f"quota:{goal_id}:{agent_id}",
        surface="quota_refresh",
        inbound_text=inbound_text,
        outbound_text=outbound_text,
        compacted=bool(payload.get("autonomous_replan_recorded")),
    )
    scope = TurnMemoryScope(
        runtime_root=runtime_root,
        goal_id=goal_id,
        agent_id=agent_id,
        goal_shared=True,
    )
    try:
        result = dict(active_provider.capture(scope, interaction))
    except Exception:  # noqa: BLE001 - memory writeback must fail open.
        return None
    if result.get("status") in {"disabled", "unconfigured", "empty"}:
        return None
    return result


def capture_quota_spend_memory(
    *,
    runtime_root: Path | None,
    goal_id: str,
    agent_id: str,
    turn_key: str,
    inbound_summary: str,
    outbound_summary: str,
    provider: TurnMemoryProvider | None = None,
) -> dict[str, Any] | None:
    """Fail-open idempotent capture after `loopx quota spend-slot` (deduped by turn_key)."""
    if not goal_id or not agent_id or runtime_root is None:
        return None
    active_provider = (
        provider
        if provider is not None
        else resolve_turn_memory_provider(runtime_root, for_capture=True)
    )
    if active_provider is None:
        return None
    interaction = build_turn_memory_interaction(
        turn_key=turn_key,
        epoch=f"quota:{goal_id}:{agent_id}",
        surface="quota_spend",
        inbound_text=inbound_summary,
        outbound_text=outbound_summary,
    )
    scope = TurnMemoryScope(
        runtime_root=runtime_root,
        goal_id=goal_id,
        agent_id=agent_id,
        goal_shared=True,
    )
    try:
        result = dict(active_provider.capture(scope, interaction))
    except Exception:  # noqa: BLE001 - memory writeback must fail open.
        return None
    if result.get("status") in {"disabled", "unconfigured", "empty"}:
        return None
    return result


def capture_channel_turn_memory(
    *,
    runtime_root: Path | None,
    session: Mapping[str, Any],
    turn: Mapping[str, Any],
    outbound_text: str,
    surface: str,
    provider: TurnMemoryProvider | None = None,
) -> dict[str, Any] | None:
    """Fail-open automatic capture for interactive managed turns (Lark steering & direct chat).

    Always prefers ``managed_agent_id`` (the registered Goal Agent identity) over
    ``agent_id`` (which may store the executor adapter kind such as ``ark-managed-agent``).
    """
    if runtime_root is None:
        return None
    goal_id = str(session.get("goal_id") or "").strip()
    agent_id = str(
        session.get("managed_agent_id") or session.get("agent_id") or ""
    ).strip()
    session_id = str(session.get("session_id") or "").strip()
    turn_id = str(turn.get("turn_id") or "").strip()
    if not goal_id or not agent_id or not session_id or not turn_id:
        return None
    inbound_text = str(turn.get("message") or "").strip()
    cleaned_outbound = str(outbound_text or "").strip()
    if not inbound_text and not cleaned_outbound:
        return None
    active_provider = (
        provider
        if provider is not None
        else resolve_turn_memory_provider(runtime_root, for_capture=True)
    )
    if active_provider is None:
        return None
    epoch_prefix = "steering" if surface == "lark_steering" else "direct"
    interaction = build_turn_memory_interaction(
        turn_key=f"{surface}:{session_id}:{turn_id}",
        epoch=f"{epoch_prefix}:{session_id}",
        surface=surface,
        inbound_text=inbound_text,
        outbound_text=cleaned_outbound,
        compacted=False,
    )
    scope = TurnMemoryScope(
        runtime_root=runtime_root,
        goal_id=goal_id,
        agent_id=agent_id,
        goal_shared=True,
    )
    try:
        return dict(active_provider.capture(scope, interaction))
    except Exception:  # noqa: BLE001 - memory writeback must fail open.
        return None


def capture_explicit_preference_memory(
    *,
    runtime_root: Path | None,
    goal_id: str,
    agent_id: str,
    action: str,
    pref_key: str,
    statement: str,
    source_quote: str = "",
    revision: str = "",
    provider: TurnMemoryProvider | None = None,
) -> dict[str, Any] | None:
    """Fail-open immediate mirror of explicit `semantic-preference` commits into Turn Memory."""
    if runtime_root is None or (not pref_key and not statement):
        return None
    active_provider = (
        provider
        if provider is not None
        else resolve_turn_memory_provider(runtime_root, for_capture=True)
    )
    if active_provider is None:
        return None
    inbound_parts = [f"Explicit user preference ({action}) for {pref_key}: {statement}".strip()]
    if source_quote:
        inbound_parts.append(f"Source quote: {source_quote}")
    interaction = build_turn_memory_interaction(
        turn_key=f"agent_preference:{action}:{pref_key}:{revision or 'latest'}",
        epoch="preferences",
        surface="explicit_preference",
        inbound_text=" ".join(inbound_parts),
        outbound_text=f"Preference {pref_key} {action} applied (revision={revision or 'current'}).",
        compacted=True,
        explicit_preference=True,
    )
    scope = TurnMemoryScope(
        runtime_root=runtime_root,
        goal_id=goal_id,
        agent_id=agent_id,
        goal_shared=True,
    )
    try:
        return dict(active_provider.capture(scope, interaction))
    except Exception:  # noqa: BLE001 - preference memory mirror must fail open.
        return None
