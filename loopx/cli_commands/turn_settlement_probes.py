"""Durable readback probes and receipt helpers for `loopx turn run-once`."""

from __future__ import annotations

from collections.abc import Callable, Mapping
import importlib
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from ..control_plane.quota.settlement import (
        QuotaSettlementReadback,
        SettlementIdentity,
        SettlementStepKind,
    )

_LAZY_IMPORTS: dict[str, tuple[str, str]] = {
    "confirm_rollout_replay": ("..rollout_event_log", "confirm_rollout_replay"),
    "turn_rollout_identity_fields": ("..cli_rollout", "turn_rollout_identity_fields"),
    "QuotaSettlementReadback": ("..control_plane.quota.settlement", "QuotaSettlementReadback"),
    "SettlementIdentity": ("..control_plane.quota.settlement", "SettlementIdentity"),
    "SettlementStepKind": ("..control_plane.quota.settlement", "SettlementStepKind"),
    "read_heartbeat_settlement": ("..control_plane.quota.settlement", "read_heartbeat_settlement"),
    "read_durable_completion_evidence": (
        "..control_plane.todos.durable_completion",
        "read_durable_completion_evidence",
    ),
    "resolve_todo_state_path": ("..control_plane.todos.path_resolution", "resolve_todo_state_path"),
}


def _resolve(name: str) -> Any:
    module_globals = globals()
    if name in module_globals:
        return module_globals[name]
    spec = _LAZY_IMPORTS.get(name)
    if spec is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr_name = spec
    return getattr(importlib.import_module(module_name, __package__), attr_name)


def __getattr__(name: str) -> Any:
    return _resolve(name)


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_LAZY_IMPORTS))

EXACT_SETTLEMENT_READBACK_NOT_FOUND = (
    "exact settlement readback unexpectedly returned not-found"
)


def resolve_turn_settlement_identity(
    transaction: Mapping[str, Any], *, goal_id: str, agent_id: str, selected_todo: Mapping[str, Any],
) -> SettlementIdentity:
    """Bind the persisted effect to this Turn, including older Turn-key receipts."""
    plan = transaction.get("settlement_plan")
    raw = plan.get("identity") if isinstance(plan, Mapping) else None
    identity = raw if isinstance(raw, Mapping) else {}
    resolved = _resolve("SettlementIdentity")(
        goal_id=str(identity.get("goal_id") or goal_id),
        agent_id=str(identity.get("agent_id") or agent_id),
        todo_id=str(identity.get("todo_id") or selected_todo.get("todo_id") or ""),
        turn_instance_id=str(
            identity.get("turn_instance_id") or transaction.get("turn_instance_id")
            or transaction.get("turn_key") or ""
        ),
        replan_obligation_id=identity.get("replan_obligation_id"),
        request_subject=identity.get("request_subject"),
        work_lane_obligation_id=identity.get("work_lane_obligation_id"),
    )
    persisted_effect_id = str(identity.get("effect_id") or "")
    if persisted_effect_id and persisted_effect_id != resolved.effect_id:
        raise ValueError("Turn settlement identity effect_id is inconsistent")
    return resolved


def require_settlement_effect_ref(
    effect_ref: str,
    step_kind: SettlementStepKind,
    *,
    settlement_identity: SettlementIdentity,
) -> None:
    expected = f"{settlement_identity.effect_id}#{step_kind.value}"
    if effect_ref != expected:
        raise ValueError(
            f"{step_kind.value} effect ref does not match Turn identity"
        )


def append_turn_settlement_event(
    effect_payload: Mapping[str, object],
    *,
    event_kind: str,
    status: str,
    details: Mapping[str, object],
    goal_id: str,
    registry_path: Path,
    runtime_root: Path,
    runtime_root_arg: str | None,
    goal_ref: Mapping[str, object] | None,
    settlement_identity: SettlementIdentity,
    append_cli_rollout_event: Callable[..., dict[str, object]],
) -> None:
    event_payload = {
        **dict(effect_payload),
        "ok": True,
        "goal_id": goal_id,
        "runtime_root": str(runtime_root),
    }
    append_cli_rollout_event(
        event_payload,
        registry_path=registry_path,
        runtime_root_arg=runtime_root_arg,
        event_kind=event_kind,
        goal_ref=goal_ref,
        agent_id=settlement_identity.agent_id,
        todo_id=settlement_identity.todo_id,
        run_id=settlement_identity.turn_instance_id,
        status=status,
        summary=f"Turn settlement {event_kind} recorded",
        details={
            **dict(details),
            "settlement_effect_id": settlement_identity.effect_id,
            **(
                {"replan_obligation_id": settlement_identity.replan_obligation_id}
                if settlement_identity.replan_obligation_id
                else {}
            ),
        },
        idempotency_fields=_resolve("turn_rollout_identity_fields")(
            goal_ref=goal_ref,
            include_todo=bool(settlement_identity.todo_id),
            include_status=event_kind == "todo_complete",
        ),
    )
    if event_payload.get("rollout_event_log_error"):
        raise OSError(f"failed to persist {event_kind} settlement receipt")


def finish_turn_explore_delivery(
    refresh: dict[str, object],
    *,
    registry_path: Path,
    runtime_root: Path,
    settlement_identity: SettlementIdentity,
) -> dict[str, object]:
    if refresh.get("explore_result") is None or refresh.get("ok") is not True:
        return refresh
    from ..capabilities.explore.result_writeback import deliver_result_attachment

    delivery = deliver_result_attachment(
        payload=refresh,
        registry_path=registry_path,
        runtime_root=runtime_root,
        goal_id=settlement_identity.goal_id,
        agent_id=settlement_identity.agent_id,
        todo_id=settlement_identity.todo_id,
        turn_instance_id=settlement_identity.turn_instance_id,
    )
    refresh["explore_result_delivery"] = delivery
    if not delivery["ok"]:
        refresh["ok"] = False
        refresh["error"] = (
            "Primary writeback committed; retry this original Turn to deliver Explore evidence"
        )
    return refresh


def read_original_settlement(
    *, runtime_root: Path, registry_path: Path, goal_ref: Mapping[str, object] | None,
    settlement_identity: SettlementIdentity,
    confirm_spend_ref: str | None = None,
    allow_absent_spend: bool = False,
    acknowledge_spend: bool = False,
) -> QuotaSettlementReadback:
    readback = _resolve("read_heartbeat_settlement")(
        runtime_root, goal_id=settlement_identity.goal_id, agent_id=settlement_identity.agent_id,
        todo_id=settlement_identity.todo_id, turn_instance_id=settlement_identity.turn_instance_id,
        replan_obligation_id=settlement_identity.replan_obligation_id,
        registry_path=registry_path, goal_ref=goal_ref, confirm_spend_ref=confirm_spend_ref,
        allow_absent_spend=allow_absent_spend, acknowledge_spend=acknowledge_spend,
    )
    if readback is None:
        raise RuntimeError(EXACT_SETTLEMENT_READBACK_NOT_FOUND)
    if readback.identity.failure is not None:
        raise ValueError("original settlement identity unavailable")
    return readback


def quota_closeout_projection(readback: QuotaSettlementReadback) -> dict[str, object]:
    """Transport the exact Quota owner's answer separately from the model result."""
    identity = readback.identity.value
    observation = (readback.writeback_run or {}).get("progress_observation")
    return {
        "effect_id": identity.effect_id if identity else None,
        "replay_phase": readback.replay_phase,
        "observation_fingerprint": observation.get("fingerprint") if isinstance(observation, Mapping) else None,
        "progress": readback.progress,
    }


def build_turn_settlement_resolvers(
    *,
    goal_id: str,
    registry_path: Path,
    runtime_root: Path,
    goal_ref: Mapping[str, object] | None,
    selected_todo: Mapping[str, object],
    settlement_identity: SettlementIdentity,
    require_effect_ref: Callable[[str, SettlementStepKind], None],
    append_settlement_event: Callable[..., None],
    finish_explore_delivery: Callable[[dict[str, object]], dict[str, object]],
    spend_confirmation_only: bool = False,
) -> tuple[
    Callable[[], dict[str, object] | None],
    Callable[[str], dict[str, object]],
    Callable[[str], dict[str, object]],
    Callable[[str], dict[str, object]],
]:
    from ..control_plane.runtime.effect_client_errors import (
        EffectRuntimeRemoteError,
        EffectRuntimeResponseAmbiguous,
    )

    def completion_readback() -> dict[str, object] | None:
        todo_id = str(selected_todo.get("todo_id") or "")
        if not todo_id:
            return None
        try:
            _state_project, state_file = _resolve("resolve_todo_state_path")(
                registry_path=registry_path,
                goal_id=goal_id,
                project=None,
                state_file=None,
            )
            return _resolve("read_durable_completion_evidence")(
                state_file,
                todo_id=todo_id,
                registry_path=registry_path,
                goal_id=goal_id,
                runtime_root=runtime_root,
                operation="outcome",
                completion_turn_key=settlement_identity.turn_instance_id,
            )
        except (OSError, ValueError):
            return None

    def terminal_completion_readback() -> dict[str, object] | None:
        todo_id = str(selected_todo.get("todo_id") or "")
        if not todo_id:
            raise ValueError("terminal completion requires one selected Todo")
        _state_project, state_file = _resolve("resolve_todo_state_path")(
            registry_path=registry_path,
            goal_id=goal_id,
            project=None,
            state_file=None,
        )
        readback = _resolve("read_durable_completion_evidence")(
            state_file,
            todo_id=todo_id,
            registry_path=registry_path,
            goal_id=goal_id,
            runtime_root=runtime_root,
            operation="terminal",
            completion_turn_key=settlement_identity.turn_instance_id,
        )
        if readback["kind"] == "absent":
            return None
        completion = readback.get("completion")
        if not isinstance(completion, dict):
            raise ValueError(
                "terminal completion readback is missing its completion"
            )
        return completion

    def original_settlement(*, confirm_spend_ref: str | None = None) -> QuotaSettlementReadback:
        return read_original_settlement(
            runtime_root=runtime_root, registry_path=registry_path, goal_ref=goal_ref,
            settlement_identity=settlement_identity, confirm_spend_ref=confirm_spend_ref,
            acknowledge_spend=confirm_spend_ref is not None,
            allow_absent_spend=confirm_spend_ref is not None and not spend_confirmation_only,
        )

    def writeback_resolver(effect_ref: str) -> dict[str, object]:
        try:
            require_effect_ref(
                effect_ref,
                _resolve("SettlementStepKind").DURABLE_WRITEBACK,
            )
            readback = original_settlement()
            run = readback.writeback_run
            event = readback.writeback_event
            if run is None and event is None:
                return {"kind": "absent"}
            if run is None:
                return {
                    "kind": "unknown",
                    "reason": "refresh-state receipt has no durable run",
                }
            if event is not None and not _resolve("confirm_rollout_replay")(runtime_root, goal_id):
                return {"kind": "unknown", "reason": "writeback receipt sync failed"}
            delivered = finish_explore_delivery(
                {
                    **run,
                    "ok": True,
                    "appended": True,
                    "idempotent_replay": True,
                    "settlement_identity": settlement_identity.as_dict(),
                }
            )
            if delivered.get("ok") is not True:
                return {
                    "kind": "unknown",
                    "reason": "original Explore delivery is still pending",
                    "explore_result_delivery": delivered.get(
                        "explore_result_delivery"
                    ),
                }
            if event is None:
                append_settlement_event(
                    run,
                    event_kind="refresh_state",
                    status="receipt_repaired",
                    details={"command": "turn recovery probe"},
                )
            committed: dict[str, object] = {
                "ok": True,
                "appended": True,
                "effect_ref": effect_ref,
                "classification": run.get("classification"),
            }
            if run.get("delivery_outcome") == "outcome_gap":
                committed["quota_closeout"] = quota_closeout_projection(
                    original_settlement() if event is None else readback,
                )
            completion = completion_readback()
            if completion is not None:
                committed["completion"] = completion
            return {"kind": "committed", "payload": committed}
        except (OSError, ValueError):
            return {"kind": "unknown", "reason": "writeback readback failed"}

    def spend_resolver(effect_ref: str) -> dict[str, object]:
        try:
            require_effect_ref(effect_ref, _resolve("SettlementStepKind").QUOTA_SPEND)
            readback = original_settlement(confirm_spend_ref=effect_ref)
            run = readback.spend_run
            event = readback.spend_event
            if run is None and event is None and not spend_confirmation_only:
                return {"kind": "absent"}
            if run is None or run.get("effect_ref") != effect_ref:
                return {
                    "kind": "unknown",
                    "reason": "quota receipt has no durable spend run",
                }
            if event is None:
                append_settlement_event(
                    run,
                    event_kind="quota_spend",
                    status="receipt_repaired",
                    details={"command": "turn recovery probe"},
                )
            elif not _resolve("confirm_rollout_replay")(runtime_root, goal_id):
                return {"kind": "unknown", "reason": "quota receipt sync failed"}
            return {
                "kind": "committed",
                "payload": {
                    "ok": True,
                    "appended": True,
                    "effect_ref": effect_ref,
                    "mode": "spend-slot",
                },
            }
        except (OSError, ValueError, EffectRuntimeRemoteError, EffectRuntimeResponseAmbiguous):
            return {"kind": "unknown", "reason": "quota readback failed"}

    def terminal_closeout_resolver(effect_ref: str) -> dict[str, object]:
        try:
            require_effect_ref(
                effect_ref,
                _resolve("SettlementStepKind").TERMINAL_CLOSEOUT,
            )
            readback = original_settlement()
            event = readback.completion_event
            completion = terminal_completion_readback()
            if event is None and completion is None:
                return {"kind": "absent"}
            if (
                completion is None
                or completion.get("continuation") != "no_followup"
            ):
                return {
                    "kind": "unknown",
                    "reason": "Todo state does not prove terminal no-followup",
                }
            if event is not None and not _resolve("confirm_rollout_replay")(runtime_root, goal_id):
                return {"kind": "unknown", "reason": "closeout receipt sync failed"}
            if event is None:
                append_settlement_event(
                    {"ok": True, "appended": True},
                    event_kind="todo_complete",
                    status="terminal_no_followup",
                    details={
                        "command": "turn recovery probe",
                        "no_followup": True,
                    },
                )
            return {
                "kind": "committed",
                "payload": {
                    "ok": True,
                    "appended": True,
                    "effect_ref": effect_ref,
                    "completion": completion,
                },
            }
        except (OSError, ValueError):
            return {"kind": "unknown", "reason": "closeout readback failed"}

    return (
        completion_readback,
        writeback_resolver,
        spend_resolver,
        terminal_closeout_resolver,
    )
