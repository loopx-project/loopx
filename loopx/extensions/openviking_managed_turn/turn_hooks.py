"""Turn-context and post-settlement hooks for OpenViking turn memory."""
from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ...control_plane.capability_hooks import TurnContextHookRegistration
from ...control_plane.turn_driver.post_settlement import PostSettlementHookRegistration
from .config import load_effective_openviking_managed_turn_setting
from .runtime import recall_managed_turn_memory, sync_managed_turn_memory
from .transport import OpenVikingManagedTurnClient

OPENVIKING_TURN_MEMORY_CAPABILITY_ID = "openviking-managed-turn"
OPENVIKING_TURN_CONTEXT_MAX_BYTES = 16 * 1024


def _extract_turn_query(payload: Mapping[str, Any], decision: Mapping[str, Any] | None) -> str:
    parts: list[str] = []
    for source in (decision, payload):
        if not isinstance(source, Mapping):
            continue
        selected = source.get("selected_todo")
        if not isinstance(selected, Mapping):
            route = source.get("route")
            if isinstance(route, Mapping):
                selected = route.get("selected_todo")
        if isinstance(selected, Mapping):
            for key in ("todo_id", "title", "text"):
                val = str(selected.get(key) or "").strip()
                if val:
                    parts.append(val)
        for key in ("primary_action", "recommended_action"):
            val = str(source.get(key) or "").strip()
            if val:
                parts.append(val)
        work = source.get("work_contract")
        if isinstance(work, Mapping):
            pa = str(work.get("primary_action") or "").strip()
            if pa:
                parts.append(pa)
            wlc = work.get("work_lane_contract")
            if isinstance(wlc, Mapping):
                for key in ("lane", "obligation"):
                    val = str(wlc.get(key) or "").strip()
                    if val:
                        parts.append(val)
        wlc = source.get("work_lane_contract")
        if isinstance(wlc, Mapping):
            for key in ("lane", "obligation"):
                val = str(wlc.get(key) or "").strip()
                if val:
                    parts.append(val)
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


def _resolve_turn_epoch(payload: Mapping[str, Any], *, goal_id: str, agent_id: str) -> str:
    session = payload.get("session")
    if isinstance(session, Mapping):
        for key in ("native_session_id", "session_id", "epoch"):
            val = str(session.get(key) or "").strip()
            if val:
                return val
    return f"quota:{goal_id}:{agent_id}"


def openviking_turn_context_registration(
    payload: Mapping[str, Any],
    *,
    runtime_root: Path,
    goal_id: str,
    agent_id: str,
    decision: Mapping[str, Any] | None = None,
    client: OpenVikingManagedTurnClient | None = None,
) -> TurnContextHookRegistration:
    """Build a TurnContextHookRegistration for pre-turn OpenViking advisory recall."""
    setting = load_effective_openviking_managed_turn_setting(runtime_root)
    enabled = setting.get("enabled") is True and setting.get("auto_recall") is True

    def produce() -> Mapping[str, Any]:
        if not enabled:
            return {"readback": {}, "context_fields": {}, "instructions": [], "result_fields": {}}
        epoch = _resolve_turn_epoch(payload, goal_id=goal_id, agent_id=agent_id)
        query = _extract_turn_query(payload, decision)
        recalled = recall_managed_turn_memory(
            runtime_root=runtime_root,
            goal_id=goal_id,
            agent_id=agent_id,
            epoch=epoch,
            query=query,
            client=client,
        )
        if not isinstance(recalled, Mapping):
            return {
                "readback": {
                    "openviking_memory": {
                        "schema_version": "openviking_managed_turn_recall_v0",
                        "status": "provider_unavailable",
                    }
                },
                "context_fields": {},
                "instructions": [],
                "result_fields": {},
            }
        prompt_block = str(recalled.get("prompt_block") or "")
        readback_summary = {
            "schema_version": recalled.get("schema_version"),
            "status": recalled.get("status"),
            "ov_session_id": recalled.get("ov_session_id"),
            **({"user_id": recalled.get("user_id")} if recalled.get("user_id") else {}),
            **({"memories_root": recalled.get("memories_root")} if recalled.get("memories_root") else {}),
            "owner_preference_count": recalled.get("owner_preference_count", 0),
            "entry_count": recalled.get("entry_count", 0),
            **({"advisory_recall": prompt_block.strip()} if prompt_block else {}),
        }
        has_bound_envelope = any(
            isinstance(payload.get(key), Mapping)
            for key in ("turn_envelope", "heartbeat_receipt", "work_contract")
        )
        context_fields: dict[str, Any] = {}
        if prompt_block and has_bound_envelope:
            context_fields["openviking_memory"] = dict(readback_summary)
        return {
            "readback": {"openviking_memory": readback_summary},
            "context_fields": context_fields,
            "instructions": [],
            "result_fields": {},
        }

    return TurnContextHookRegistration(
        hook_id="openviking-managed-turn.turn-context",
        capability_id=OPENVIKING_TURN_MEMORY_CAPABILITY_ID,
        readback_slots=("openviking_memory",) if enabled else (),
        producer=produce,
        max_result_bytes=OPENVIKING_TURN_CONTEXT_MAX_BYTES,
    )


def openviking_settlement_registration(
    payload: Mapping[str, Any],
    *,
    runtime_root: Path,
    goal_id: str,
    agent_id: str,
    client: OpenVikingManagedTurnClient | None = None,
) -> PostSettlementHookRegistration | None:
    """Build a PostSettlementHookRegistration for post-turn OpenViking epoch sync."""
    setting = load_effective_openviking_managed_turn_setting(runtime_root)
    if setting.get("enabled") is not True or setting.get("auto_sync") is not True:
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
        return sync_managed_turn_memory(
            runtime_root=runtime_root,
            goal_id=goal_id,
            agent_id=agent_id,
            epoch=epoch,
            turn_key=turn_key,
            inbound_summary=inbound,
            outbound_summary=outbound,
            compacted=bool(result.get("compaction_observed") or result.get("compacted")),
            client=client,
        )

    return PostSettlementHookRegistration(
        "openviking-managed-turn.settlement",
        OPENVIKING_TURN_MEMORY_CAPABILITY_ID,
        settle_callback,
    )


def sync_direct_managed_turn_openviking(
    *,
    runtime_root: Path | None,
    session: Mapping[str, object],
    turn: Mapping[str, object],
    response: Mapping[str, object],
) -> None:
    """Fail-open OpenViking sync for direct/web turns on registered managed employee sessions."""
    managed_agent_id = str(session.get("managed_agent_id") or "").strip()
    goal_id = str(session.get("goal_id") or "").strip()
    if not managed_agent_id or not goal_id or turn.get("origin") == "lark":
        return
    turn_id = str(turn.get("turn_id") or "").strip()
    session_id = str(session.get("session_id") or "").strip()
    if not turn_id or not session_id:
        return
    try:
        sync_managed_turn_memory(
            runtime_root=runtime_root,
            goal_id=goal_id,
            agent_id=managed_agent_id,
            epoch=f"direct:{session_id}",
            turn_key=f"direct:{turn_id}",
            inbound_summary=str(turn.get("message") or ""),
            outbound_summary=str(response.get("message") or ""),
            compacted=True,
        )
    except Exception:  # noqa: BLE001 - OpenViking memory writeback must fail open.
        return
