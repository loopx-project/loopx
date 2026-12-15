"""Reward Memory lifecycle hooks for quota CLI projections."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from ..control_plane.quota.settlement import QuotaSettlementReadback


_PAUSED_EXTERNAL_DELIVERY_REASONS = frozenset(
    {
        "suppressed",
        "resume_confirmation_required",
        "invalid_pause_history",
        "resume_key_mismatch",
    }
)


def _external_delivery_paused_for_settlement(
    payload: Mapping[str, Any],
    *,
    runtime_root: Path,
    readback: QuotaSettlementReadback,
) -> bool:
    """Fail closed when external sink delivery is paused or corrupted for this settlement."""
    if payload.get("external_sink_delivery_authorized") is False:
        return True
    payload_delivery = payload.get("external_delivery")
    if isinstance(payload_delivery, Mapping) and payload_delivery.get("authorized") is False:
        return True
    readback_delivery = getattr(readback, "external_delivery", None)
    if isinstance(readback_delivery, Mapping):
        if readback_delivery.get("reason") in _PAUSED_EXTERNAL_DELIVERY_REASONS:
            return True
        if readback_delivery.get("error_code"):
            return True
    identity = readback.identity.value
    if identity is None:
        return False
    from ..rollout_event_log import load_rollout_events, rollout_event_log_path

    log_path = rollout_event_log_path(runtime_root, identity.goal_id)
    try:
        events = load_rollout_events(log_path)
    except (OSError, ValueError):
        return True
    identity_todo = identity.todo_id or None
    identity_replan = getattr(identity, "replan_obligation_id", None) or None
    previous_event_id: str | None = None
    state: str | None = None
    active_key: str | None = None
    for event in events:
        if (
            event.get("event_kind") != "refresh_external_delivery"
            or event.get("goal_id") != identity.goal_id
            or event.get("agent_id") != identity.agent_id
            or event.get("run_id") != identity.turn_instance_id
            or (event.get("todo_id") or None) != identity_todo
        ):
            continue
        details = event.get("details")
        if not isinstance(details, Mapping):
            return True
        if (details.get("replan_obligation_id") or None) != identity_replan:
            continue
        event_id = event.get("event_id")
        next_state = details.get("state")
        resume_key = details.get("resume_key")
        if (
            details.get("schema_version") != "refresh_external_delivery_v0"
            or details.get("settlement_effect_id") != identity.effect_id
            or not isinstance(event_id, str)
            or next_state not in ("paused", "ready")
            or not isinstance(resume_key, str)
            or not resume_key
        ):
            return True
        if event_id == previous_event_id:
            continue
        if next_state == "paused":
            if state == "paused":
                return True
            state = "paused"
            active_key = resume_key
        else:
            if state != "paused" or resume_key != active_key:
                return True
            state = "ready"
        previous_event_id = event_id
    return state == "paused"


def stage_reward_memory_outcome_candidate(
    payload: dict[str, Any],
    *,
    registry_path: Path,
    runtime_root: Path,
    goal_id: str,
    agent_id: str,
    todo_id: str,
    turn_instance_id: str,
    reflection_json: str,
    validation_workspace: Path,
) -> None:
    """Attach a privately staged outcome candidate after a valid refresh."""
    from ..capabilities.reward_memory.codex_app_outcome import (
        stage_codex_app_turn_outcome_candidate_fail_open,
    )

    settlement_identity = payload.get("settlement_identity")
    settlement_identity = (
        settlement_identity if isinstance(settlement_identity, Mapping) else {}
    )
    state = payload.get("state")
    state = state if isinstance(state, Mapping) else {}
    payload["reward_memory_outcome_candidate"] = (
        stage_codex_app_turn_outcome_candidate_fail_open(
            registry_path=registry_path,
            runtime_root=runtime_root,
            goal_id=goal_id,
            agent_id=agent_id,
            todo_id=todo_id,
            turn_instance_id=turn_instance_id,
            effect_id=str(settlement_identity.get("effect_id") or ""),
            state_file=Path(str(state.get("path") or "")),
            validation_workspace=validation_workspace,
            reflection_json=reflection_json,
            observed_at=str(payload.get("generated_at") or ""),
        )
    )


def reward_memory_candidate_details(payload: Mapping[str, Any]) -> dict[str, str]:
    candidate = payload.get("reward_memory_outcome_candidate")
    candidate = candidate if isinstance(candidate, Mapping) else {}
    return {
        "reward_memory_candidate_id": str(candidate.get("candidate_id") or ""),
        "reward_memory_candidate_status": str(candidate.get("status") or ""),
        "reward_memory_reflection_digest": str(
            candidate.get("reflection_digest") or ""
        ),
    }


def attach_reward_memory_ingest_after_spend(
    payload: dict[str, Any],
    *,
    execute: bool,
    runtime_root: Path,
    registry_path: Path,
    readback: QuotaSettlementReadback,
) -> None:
    if not execute or payload.get("ok") is not True:
        return
    identity = readback.identity.value
    writeback_event = readback.writeback_event
    details_value = (
        writeback_event.get("details") if isinstance(writeback_event, Mapping) else None
    )
    details: Mapping[str, Any] = details_value if isinstance(details_value, Mapping) else {}
    candidate_id = str(details.get("reward_memory_candidate_id") or "").strip()
    if (identity is None or not identity.todo_id
            or readback.writeback.failure is not None or readback.spend.failure is not None):
        return
    if not _external_delivery_paused_for_settlement(
        payload,
        runtime_root=runtime_root,
        readback=readback,
    ):
        from ..capabilities.turn_memory.hooks import capture_quota_spend_memory

        tm_sync = capture_quota_spend_memory(
            runtime_root=runtime_root,
            goal_id=identity.goal_id,
            agent_id=identity.agent_id,
            turn_key=str(identity.effect_id or identity.turn_instance_id or ""),
            inbound_summary=str(identity.todo_id or ""),
            outbound_summary=str(
                (writeback_event.get("summary") if isinstance(writeback_event, Mapping) else "")
                or details.get("summary")
                or details.get("classification")
                or ""
            ),
        )
        if tm_sync is not None:
            payload["openviking_memory_sync"] = tm_sync
    if not candidate_id:
        from ..capabilities.reward_memory.sidecar_paths import (
            codex_app_outcome_directory_missing,
        )

        if codex_app_outcome_directory_missing(
            registry_path, goal_id=identity.goal_id, agent_id=identity.agent_id,
        ):
            return
    from ..capabilities.reward_memory.turn_hooks import run_staged_memory_settlement

    result = (
        run_staged_memory_settlement(
            registry_path=registry_path,
            goal_id=identity.goal_id,
            agent_id=identity.agent_id,
            todo_id=identity.todo_id,
            turn_instance_id=identity.turn_instance_id,
            effect_id=identity.effect_id,
            candidate_id=candidate_id,
            runtime_root=runtime_root,
            writeback_appended=readback.writeback.failure is None,
            spend_appended=readback.spend.failure is None,
        )
    )
    if result is not None:
        payload["reward_memory_ingest"] = result


def attach_reward_memory_recall_after_should_run(
    payload: dict[str, Any],
    *,
    quota_command: str,
    heartbeat_turn_id: str | None,
    registry_path: Path,
    goal_id: str,
    agent_id: str,
    decision: Mapping[str, Any] | None = None,
    runtime_root: Path | None = None,
) -> None:
    from ..control_plane.quota.heartbeat_receipt import turn_context_heartbeat_receipt

    if (
        quota_command != "should-run"
        or not heartbeat_turn_id
        or turn_context_heartbeat_receipt(payload) is None
    ):
        return
    from ..capabilities.turn_context import attach_turn_context

    attach_turn_context(
        payload,
        registry_path=registry_path,
        goal_id=goal_id,
        agent_id=agent_id,
        decision=payload if decision is None else decision,
        turn_instance_id=heartbeat_turn_id,
        runtime_root=runtime_root,
    )
