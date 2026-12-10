from __future__ import annotations
from .turn_contract_generated import LoopXTurnRoute  # compatibility re-export

import json
from collections.abc import Mapping
from enum import StrEnum
from hashlib import sha256
from typing import Any

from ...hosts.capabilities import get_builtin_host_capabilities
from ..agent_context import envelope_agent_context
from ..effect_program import SettlementIdentity
from ..effect_runtime import EffectRuntimeRejected
from ..quota.effective_action import EffectiveAction
from .subagent_host_adapter import (
    project_child_context_adapter,
    supported_child_context_modes,
)
from .subagent_execution_topology import (
    bind_child_operations_to_topology,
    build_subagent_execution_topology,
)
from ..quota.turn_envelope import (
    COMPLETE_TURN_PLAN_SCHEMA_VERSION as COMPLETE_TURN_PLAN_SCHEMA_VERSION,
    selected_turn_todo as selected_turn_todo,
    read_turn_plan_work as read_turn_plan_work,
    turn_host_lineage as turn_host_lineage,
    LOOPX_TURN_PLAN_SCHEMA_VERSION as LOOPX_TURN_PLAN_SCHEMA_VERSION,
    turn_plan_host_source,
    assert_turn_envelope_consumer_version,
    _turn_envelope_result,
    turn_envelope_scoped_settlement_identity,
)
from ..scheduler.execution_context import (
    scheduler_execution_context_for_turn,
)
from .transaction import build_loopx_turn_transaction_plan


LOOPX_TURN_SESSION_BINDING_SCHEMA_VERSION = "loopx_turn_session_binding_v0"
LOOPX_ITERATION_CONTEXT_POLICY_SCHEMA_VERSION = (
    "loopx_iteration_context_policy_v0"
)
LOOPX_CHILD_HOST_OPERATION_SCHEMA_VERSION = "loopx_child_host_operation_v0"
_ABSENT_WORK_CONTRACT = object()

SUPPORTED_HOSTS = {
    "codex-cli", "codex-app-server", "claude-code", "dsh", "oar", "ark-managed-agent", "generic-cli",
}
SUPPORTED_EXECUTION_MODES = {"interactive-visible", "isolated-headless"}
SUPPORTED_ITERATION_CONTEXT_POLICIES = {"fresh", "resume"}


class SessionBindingScope(StrEnum):
    TODO = "todo"
    AGENT = "agent"


def session_identity_fields(scope: str) -> tuple[str, ...]:
    """Conversation identity is independent of a Turn's settlement identity."""
    selected = SessionBindingScope(scope)
    if selected is SessionBindingScope.TODO:
        return ("goal_id", "agent_id", "todo_id")
    return ("goal_id", "agent_id")


class FailedTurnSessionRecoveryError(ValueError):
    """Typed public-safe refusal to resume a failed Turn's Host Session."""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason


def _mapping(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}


def _historical_route_text(envelope: Mapping[str, Any]) -> dict[str, str]:
    """Retain Python str/or encoding for historical, non-string JSON scalars.

    This codec selects no route; the TypeScript owner applies every gate.
    Complete contracts do not accept these historical decoding hints.
    """
    signature = _mapping(envelope.get("action_signature"))
    orchestration = _mapping(envelope.get("task_orchestration_contract"))
    return {"source_hash": str(signature.get("source_hash") or ""),
            "envelope_hash": str(signature.get("envelope_hash") or ""),
            "effective_action": str(envelope.get("effective_action") or ""),
            **({"primary_todo_id": str(orchestration.get("primary_todo_id") or "").strip()}
               if "primary_todo_id" in orchestration else {})}


def _typed_route(envelope: Mapping[str, Any]) -> LoopXTurnRoute:
    """Compatibility transport to the shared TypeScript route owner."""
    return LoopXTurnRoute(_turn_envelope_result(
        "driver_route", envelope=dict(envelope), historical_route_text=_historical_route_text(envelope),
    )["route"])


def captured_todo_text_sha256(
    envelope: Mapping[str, Any], *, todo_id: str,
    work_contract: object = _ABSENT_WORK_CONTRACT,
) -> str | None:
    """Use the shared task-source owner; omitted contracts decode old journals."""
    try:
        result = _turn_envelope_result(
            "captured_todo_text", envelope=dict(envelope), todo_id=todo_id,
            **({"payload": work_contract} if work_contract is not _ABSENT_WORK_CONTRACT else {}),
        )
    except EffectRuntimeRejected as exc:
        raise ValueError(str(exc)) from exc
    digest = result.get("sha256")
    if digest is not None and not isinstance(digest, str):
        raise RuntimeError("Turn captured task source hash must be a string or null")
    return digest


def read_turn_execution_context(
    plan: Mapping[str, Any], envelope: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Read complete execution facts in one call; decode old journals as before."""
    if plan.get("schema_version") == COMPLETE_TURN_PLAN_SCHEMA_VERSION or "work_contract" in plan:
        try:
            from ..quota.turn_envelope import complete_turn_host_source

            result = complete_turn_host_source(turn_plan_host_source(plan), operation="execution_context")
            assert result is not None
        except EffectRuntimeRejected as exc:
            raise ValueError(str(exc)) from exc
        if result.get("sha256") is not None and not isinstance(result["sha256"], str):
            raise RuntimeError("Turn captured task source hash must be a string or null")
        return result
    envelope = _mapping(plan.get("turn_envelope")) if envelope is None else envelope
    selected = selected_turn_todo(envelope)
    return {
        "selected_todo": selected,
        "sha256": captured_todo_text_sha256(envelope, todo_id=str(selected.get("todo_id") or "")),
        "effective_action": envelope.get("effective_action"),
        "writeback": envelope.get("writeback") if isinstance(envelope.get("writeback"), dict) else {},
        "replan_guard_scoped": "replan_action_packet" in envelope,
        "replan_action_packet": envelope.get("replan_action_packet"),
    }


def _receipt_bound_scoped_identity(
    envelope: Mapping[str, Any], *, turn_instance_id: str | None,
) -> SettlementIdentity | None:
    """Transport the quota owner's signed binding; never invent an obligation.

    Older Todo envelopes retain their established construction. Empty-frontier
    planning needs the existing scoped identity from the complete settlement
    plan, as well as its matching semantic obligation and original Turn.
    """
    raw = turn_envelope_scoped_settlement_identity(envelope, turn_instance_id=turn_instance_id)
    if raw is None:
        return None
    return SettlementIdentity.from_runtime_payload(raw)


def _turn_lineage(
    envelope: Mapping[str, Any],
    *,
    work_contract: object = _ABSENT_WORK_CONTRACT,
    projection: Mapping[str, Any] | None = None,
    settlement_identity: SettlementIdentity | None = None,
) -> dict[str, str]:
    resolved = projection if projection is not None else _turn_envelope_result(
        "driver_lineage", envelope=dict(envelope),
        **({"payload": work_contract} if work_contract is not _ABSENT_WORK_CONTRACT else
           {"historical_route_text": _historical_route_text(envelope)}),
    )
    signature = resolved["action_signature"]
    selected_todo = _mapping(_mapping(signature.get("action")).get("selected_todo"))
    if work_contract is _ABSENT_WORK_CONTRACT:
        # Historical journals retain the exact decoder and JSON preimage.
        identity: Mapping[str, Any] = {"goal_id": envelope.get("goal_id"), "agent_id": envelope.get("agent_id"),
                    "todo_id": selected_todo.get("todo_id")}
    else:
        identity = resolved
    # Persisted Turn keys depend on Python's JSON number encoding. Keep this
    # transport codec while the TS owner selects and validates identity facts.
    lineage = {
        **{field: str(identity.get(field) or "") for field in ("goal_id", "agent_id", "todo_id")},
        "action_hash": "sha256:" + sha256(json.dumps(
            signature, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        ).encode("utf-8")).hexdigest(),
    }
    if settlement_identity is not None:
        if settlement_identity.request_subject is not None:
            lineage["request_binding_id"] = settlement_identity.binding_id
        elif settlement_identity.work_lane_obligation_id is not None:
            lineage["work_lane_obligation_id"] = settlement_identity.work_lane_obligation_id
        elif settlement_identity.replan_obligation_id is not None:
            lineage["replan_obligation_id"] = settlement_identity.replan_obligation_id
    return lineage


def _session_plan(
    *,
    route: LoopXTurnRoute,
    lineage: Mapping[str, str],
    session_binding: Mapping[str, Any] | None,
    iteration_context_policy: str,
    session_scope: str = "agent",
) -> tuple[dict[str, Any], str | None]:
    """Transport both real callers to the single TypeScript session policy.

    Keep invalid-scope exception precedence and Python's historical scalar
    encoding. Neither this codec nor the persisted session-key helper selects
    whether a Host starts, resumes or rejects a conversation.
    """
    session_identity_fields(session_scope)
    binding = dict(session_binding or {})
    result = _turn_envelope_result(
        "session_plan", route=route.value, lineage=dict(lineage),
        # Only presence and the schema token cross this boundary. Unrelated
        # provider fields (including non-JSON metadata) are never decision input.
        session_binding=({"schema_version": binding.get("schema_version")
                          if isinstance(binding.get("schema_version"), str) else None}
                         if binding else {}),
        binding_identity_text={field: str(binding.get(field) or "")
                               for field in ("goal_id", "agent_id", "todo_id")},
        iteration_context_policy=iteration_context_policy, session_scope=session_scope,
    )
    return result["session"], result["error"]


def reconcile_failed_turn_session_request(
    request: Mapping[str, Any],
    *,
    session_binding: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Re-authorize a journaled host request against one current binding."""

    envelope = _mapping(request.get("turn_envelope"))
    try:
        from ..quota.turn_envelope import complete_turn_host_source

        projection = complete_turn_host_source(turn_plan_host_source(request), operation="driver_lineage")
        if projection is None:
            projection = _turn_envelope_result(
                "driver_lineage", envelope=envelope,
                historical_route_text=_historical_route_text(envelope),
            )
        selected_todo = _mapping(_mapping(projection["action_signature"].get("action")).get("selected_todo"))
        settlement_identity = None
        if not selected_todo:
            if "work_contract" in request:
                raw = projection["scoped_settlement_identity"]
                settlement_identity = None if raw is None else SettlementIdentity.from_runtime_payload(raw)
            else:
                settlement_identity = _receipt_bound_scoped_identity(envelope, turn_instance_id=None)
        lineage = _turn_lineage(
            envelope, projection=projection,
            work_contract=request.get("work_contract", _ABSENT_WORK_CONTRACT),
            settlement_identity=settlement_identity,
        )
    except (ValueError, RuntimeError) as exc:
        raise FailedTurnSessionRecoveryError("turn_lineage_missing", str(exc)) from exc
    planned_session = _mapping(request.get("session"))
    try:
        session, session_error = _session_plan(
            route=LoopXTurnRoute.READY_FOR_HOST,
            lineage=lineage,
            session_binding=session_binding,
            iteration_context_policy="resume",
            session_scope=str(_mapping(planned_session.get("context_policy")).get("binding_scope") or "todo"),
        )
    except (ValueError, RuntimeError) as exc:
        # A lost or unavailable policy response is still a failed Host Session
        # check. Keep it inside the journal's structured recovery decision so
        # callers can preserve the original Turn instead of treating the retry
        # as an unrelated execution ambiguity.
        raise FailedTurnSessionRecoveryError(
            "session_policy_unavailable",
            "failed-Turn recovery session policy is unavailable",
        ) from exc
    if session_error:
        status = str(session.get("binding_status") or "")
        reason = {
            "missing_turn_lineage": "turn_lineage_missing",
            "unsupported_schema": "session_binding_schema_unsupported",
            "identity_mismatch": "session_binding_identity_mismatch",
        }.get(status, "session_binding_rejected")
        raise FailedTurnSessionRecoveryError(
            reason,
            f"failed-Turn recovery {session_error}",
        )
    if session.get("action") != "resume":
        raise FailedTurnSessionRecoveryError(
            "session_binding_missing",
            "failed-Turn recovery requires a compatible persisted session binding",
        )

    planned_action = str(planned_session.get("action") or "")
    if planned_action not in {"start_new", "resume"}:
        raise FailedTurnSessionRecoveryError(
            "planned_session_action_unsupported",
            "failed-Turn recovery requires a start_new or resume session action",
        )
    if planned_action == "resume":
        return dict(request)
    return {
        **request,
        "session": {
            **session,
            "binding_status": "failed_turn_recovery",
        },
    }


def _child_host_operations(
    envelope: Mapping[str, Any],
    *,
    host: str,
) -> list[dict[str, Any]]:
    orchestration = _mapping(envelope.get("task_orchestration_contract"))
    if (
        orchestration.get("schema_version") != "task_orchestration_contract_v2"
        or orchestration.get("mode") != "adaptive"
    ):
        return []
    lanes = orchestration.get("eligible_child_lanes")
    if not isinstance(lanes, list):
        return []
    brief_defaults = _mapping(orchestration.get("child_brief_defaults"))
    if brief_defaults.get("schema_version") != "subagent_control_plane_handoff_v0":
        return []
    supported_contexts = supported_child_context_modes(host)
    if not supported_contexts:
        return []
    child_operations: list[dict[str, Any]] = []
    for lane in lanes:
        if not isinstance(lane, Mapping):
            continue
        brief = {**brief_defaults, **_mapping(lane.get("child_brief"))}
        brief["evidence_boundary"] = {
            "task_domain": brief.get("task_domain"),
            "task_repository": brief.get("task_repository"),
            "required_write_scopes": list(brief.get("required_write_scopes") or []),
        }
        context_policy = _mapping(brief.get("context_policy"))
        recommended = str(context_policy.get("default") or "fresh")
        allowed_contexts = context_policy.get("allowed")
        if not isinstance(allowed_contexts, list):
            allowed_contexts = [recommended]
        available_contexts = [
            context for context in allowed_contexts if context in supported_contexts
        ]
        child_operations.append(
            {
                "schema_version": LOOPX_CHILD_HOST_OPERATION_SCHEMA_VERSION,
                "todo_id": str(lane.get("todo_id") or "") or None,
                "host": host,
                "selection_owner": "task_coordinator",
                "recommended_context": recommended,
                "available_contexts": available_contexts,
                "brief": brief,
                "result_channel": "public_safe_typed_evidence",
                "writeback_owner": str(
                    orchestration.get("writeback_owner") or "task_coordinator"
                ),
            }
        )
    return child_operations


def _bind_host_child_operations(
    child_operations: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    bound: list[dict[str, Any]] = []
    for operation in child_operations:
        context_mode = str(operation.get("recommended_context") or "")
        adapter = project_child_context_adapter(
            host=str(operation.get("host") or ""),
            context_mode=context_mode,
        )
        if adapter is None:
            continue
        bound.append(
            {
                **operation,
                "host_adapter": adapter,
            }
        )
    return bound


def is_signed_todoless_autonomous_replan_contract(
    decision: Mapping[str, Any],
    *,
    expected_turn_instance_id: str | None = None,
    expected_replan_obligation_id: str | None = None,
) -> bool:
    """Verify via the signed contract that this Turn is a Todo-less autonomous replan."""
    if not isinstance(decision, Mapping):
        return False
    if decision.get("schema_version") != "loopx_turn_envelope_v1" and "contract_binding" not in decision:
        return False
    try:
        projection = _turn_envelope_result(
            "planning_facts",
            payload=decision,
            **({"turn_instance_id": expected_turn_instance_id} if expected_turn_instance_id is not None else {}),
        )
    except (ValueError, RuntimeError):
        return False
    if projection.get("route") != LoopXTurnRoute.REPLAN_REQUIRED.value:
        return False
    if projection.get("todo_id") or projection.get("scoped_identity_error"):
        return False
    selected = _mapping(_mapping(projection.get("action_signature")).get("action")).get("selected_todo")
    if isinstance(selected, Mapping) and selected.get("todo_id"):
        return False
    raw_identity = projection.get("scoped_settlement_identity")
    if not isinstance(raw_identity, Mapping):
        return False
    if (
        raw_identity.get("binding_kind") != "autonomous_replan"
        or raw_identity.get("todo_id")
        or not isinstance(raw_identity.get("replan_obligation_id"), str)
        or not raw_identity.get("replan_obligation_id")
    ):
        return False
    if (
        expected_replan_obligation_id is not None
        and raw_identity.get("replan_obligation_id") != expected_replan_obligation_id
    ):
        return False
    return decision.get("effective_action") == EffectiveAction.AUTONOMOUS_REPLAN_REQUIRED.value


_SCOPED_WORK_LANE_EFFECTIVE_ACTIONS = frozenset({
    EffectiveAction.LARK_INBOX_REPLY_DUE.value,
    EffectiveAction.OPERATOR_INBOX_MATERIAL_REVIEW_DUE.value,
})


def is_signed_todoless_work_lane_contract(
    decision: Mapping[str, Any],
    *,
    expected_turn_instance_id: str | None = None,
    expected_work_lane_obligation_id: str | None = None,
) -> bool:
    """Verify via the signed contract that this Turn is a Todo-less blocking work lane."""
    if not isinstance(decision, Mapping):
        return False
    if decision.get("schema_version") != "loopx_turn_envelope_v1" and "contract_binding" not in decision:
        return False
    if decision.get("effective_action") not in _SCOPED_WORK_LANE_EFFECTIVE_ACTIONS:
        return False
    try:
        projection = _turn_envelope_result(
            "planning_facts",
            payload=decision,
            **({"turn_instance_id": expected_turn_instance_id} if expected_turn_instance_id is not None else {}),
        )
    except (ValueError, RuntimeError):
        return False
    if projection.get("route") != LoopXTurnRoute.READY_FOR_HOST.value:
        return False
    if projection.get("todo_id") or projection.get("scoped_identity_error"):
        return False
    selected = _mapping(_mapping(projection.get("action_signature")).get("action")).get("selected_todo")
    if isinstance(selected, Mapping) and selected.get("todo_id"):
        return False
    raw_identity = projection.get("scoped_settlement_identity")
    if not isinstance(raw_identity, Mapping):
        return False
    if (
        raw_identity.get("binding_kind") != "work_lane"
        or raw_identity.get("todo_id")
        or not isinstance(raw_identity.get("work_lane_obligation_id"), str)
        or not raw_identity.get("work_lane_obligation_id")
    ):
        return False
    if (
        expected_work_lane_obligation_id is not None
        and raw_identity.get("work_lane_obligation_id") != expected_work_lane_obligation_id
    ):
        return False
    return True


def resolve_turn_session_scope(
    *,
    host: str,
    requested_session_scope: str | None,
    codex_operation_tools: bool = False,
    dsh_operation_module: object = None,
    dsh_runner: object = None,
    delegated_request: bool = False,
    decision: Mapping[str, Any] | None = None,
    expected_turn_instance_id: str | None = None,
    expected_replan_obligation_id: str | None = None,
    expected_work_lane_obligation_id: str | None = None,
    native_in_process_host: bool = False,
) -> str:
    """Select conversation session scope shared between planning and launch recheck."""
    if native_in_process_host and host in {"oar", "ark-managed-agent"}:
        return (
            requested_session_scope
            if requested_session_scope is not None
            else SessionBindingScope.AGENT.value
        )
    capabilities = get_builtin_host_capabilities(host) if host in SUPPORTED_HOSTS else None
    if capabilities is None or not capabilities.supports("session_identity_binding"):
        return SessionBindingScope.TODO.value
    if capabilities.supports("managed_thread_resume"):
        if delegated_request:
            return SessionBindingScope.AGENT.value
        if not codex_operation_tools:
            return (
                requested_session_scope
                if requested_session_scope is not None
                else SessionBindingScope.AGENT.value
            )
        return SessionBindingScope.TODO.value
    if (
        not dsh_operation_module
        and not dsh_runner
        and requested_session_scope != SessionBindingScope.TODO.value
        and decision is not None
        and (
            is_signed_todoless_autonomous_replan_contract(
                decision,
                expected_turn_instance_id=expected_turn_instance_id,
                expected_replan_obligation_id=expected_replan_obligation_id,
            )
            or is_signed_todoless_work_lane_contract(
                decision,
                expected_turn_instance_id=expected_turn_instance_id,
                expected_work_lane_obligation_id=expected_work_lane_obligation_id,
            )
        )
    ):
        return SessionBindingScope.AGENT.value
    return SessionBindingScope.TODO.value


def _validate_agent_session_scope(
    *,
    native_thread_resume: bool,
    session_scope: str,
    current: bool,
    projection: Mapping[str, Any],
    contract_error: str | None,
    selected_todo: Mapping[str, Any],
    identity_error: str | None,
    settlement_identity: SettlementIdentity | None,
    envelope: Mapping[str, Any],
) -> None:
    if native_thread_resume or session_scope == "todo":
        return
    raw_route = LoopXTurnRoute(projection["route"]) if contract_error is None else LoopXTurnRoute.CONTRACT_ERROR
    valid_todoless_replan = (
        raw_route is LoopXTurnRoute.REPLAN_REQUIRED
        and settlement_identity is not None
        and settlement_identity.binding_kind == "autonomous_replan"
        and bool(settlement_identity.replan_obligation_id)
        and envelope.get("effective_action") == EffectiveAction.AUTONOMOUS_REPLAN_REQUIRED.value
    )
    valid_todoless_work_lane = (
        raw_route is LoopXTurnRoute.READY_FOR_HOST
        and settlement_identity is not None
        and settlement_identity.binding_kind == "work_lane"
        and bool(settlement_identity.work_lane_obligation_id)
        and envelope.get("effective_action") in _SCOPED_WORK_LANE_EFFECTIVE_ACTIONS
    )
    if not (
        current
        and not selected_todo
        and identity_error is None
        and settlement_identity is not None
        and not settlement_identity.todo_id
        and (valid_todoless_replan or valid_todoless_work_lane)
    ):
        raise ValueError("agent session scope requires a Codex conversation host")


def _project_turn_plan_route(
    route: LoopXTurnRoute,
    *,
    effective_action: object,
    would_invoke_host: bool,
    selected_todo: Mapping[str, Any],
    projection: Mapping[str, Any],
) -> dict[str, Any]:
    payload = {
        "schema_version": "loopx_turn_route_v0",
        "kind": route.value,
        "effective_action": effective_action,
        "would_invoke_host": would_invoke_host,
        "host_invocation_allowed": False,
        "selected_todo": selected_todo or None,
    }
    if route is LoopXTurnRoute.BLOCKED and "material_review_source" in projection:
        payload.update(
            material_review_source=projection["material_review_source"],
            reason="The captured Inbox page has no managed execution binding.",
        )
    return payload


def build_loopx_turn_plan(
    turn_envelope: Mapping[str, Any],
    *,
    host: str,
    execution_mode: str,
    scheduler_owner: str | None = None,
    session_binding: Mapping[str, Any] | None = None,
    turn_instance_id: str | None = None,
    iteration_context_policy: str = "resume",
    session_scope: str | None = None,
    goal_ref: Mapping[str, object] | None = None,
    inspect_plan: bool = False,
    inspect_material: bool = False,
    include_selected_work_basis: bool = False,
    native_in_process_host: bool = False,
) -> dict[str, Any]:
    """Plan from one complete source or one recorded v0 envelope."""

    if host not in SUPPORTED_HOSTS:
        raise ValueError(f"unsupported LoopX Turn host: {host}")
    if execution_mode not in SUPPORTED_EXECUTION_MODES:
        raise ValueError(f"unsupported LoopX Turn execution mode: {execution_mode}")
    if iteration_context_policy not in SUPPORTED_ITERATION_CONTEXT_POLICIES:
        raise ValueError(
            "iteration context policy must be fresh or resume"
        )
    capabilities = get_builtin_host_capabilities(host)
    flags = capabilities.supported_capabilities if capabilities is not None else ()
    native_in_process_oar = native_in_process_host and host in {"oar", "ark-managed-agent"}
    native_thread_resume = "managed_thread_resume" in flags or native_in_process_oar
    if session_scope is None:
        session_scope = "agent" if native_thread_resume else "todo"
    session_identity_fields(session_scope)
    if session_scope != "todo" and "session_identity_binding" not in flags and not native_in_process_oar:
        raise ValueError("agent session scope requires a Codex conversation host")

    execution_context = scheduler_execution_context_for_turn(
        host=host,
        execution_mode=execution_mode,
        scheduler_owner=scheduler_owner,
    )
    supplied = dict(turn_envelope)
    # Preserve an explicitly supplied complete carrier even when its version
    # is unsupported. The typed reader must reject it, not try a legacy route.
    current = supplied.get("schema_version") == "loopx_turn_envelope_v1" or "contract_binding" in supplied
    envelope = supplied
    contract_error = None
    if not current:
        # Historical inputs retain their version-gate diagnostics. Complete
        # inputs reach that same gate inside driver_lineage's checked source;
        # sending the envelope separately would repeat the pure RPC.
        try:
            assert_turn_envelope_consumer_version(envelope)
        except (ValueError, RuntimeError) as exc:
            contract_error = str(exc)
    # Check the complete source before route/session/transaction planning. Reuse
    # the action-hash boundary rather than adding a separate identity call.
    if current:
        projection = _turn_envelope_result("planning_facts", payload=supplied,
            turn_instance_id=turn_instance_id,
            **({"inspect_plan": True} if inspect_plan else {}),
            **({"inspect_material": True} if inspect_material else {}),
            **({"include_selected_work_basis": True} if include_selected_work_basis else {}))
        envelope = _mapping(projection["work"])
    else:
        projection = _turn_envelope_result("driver_lineage", envelope=envelope,
            historical_route_text=_historical_route_text(envelope))
    selected_todo = _mapping(_mapping(projection["action_signature"].get("action")).get("selected_todo"))
    route = (
        LoopXTurnRoute(projection["route"])
        if execution_context.ok and contract_error is None
        else LoopXTurnRoute.CONTRACT_ERROR
    )
    settlement_identity = None
    identity_error = None
    if route is LoopXTurnRoute.REPLAN_REQUIRED or (route is LoopXTurnRoute.READY_FOR_HOST and not selected_todo):
        try:
            if current:
                if projection.get("scoped_identity_error"):
                    raise ValueError(projection["scoped_identity_error"])
                raw = projection.get("scoped_settlement_identity")
                settlement_identity = SettlementIdentity.from_runtime_payload(raw) if raw is not None else None
            else:
                settlement_identity = _receipt_bound_scoped_identity(
                    envelope, turn_instance_id=turn_instance_id,
                )
        except (ValueError, RuntimeError) as exc:
            identity_error = str(exc)
            route = LoopXTurnRoute.CONTRACT_ERROR
        if not selected_todo and identity_error is None:
            if settlement_identity is None:
                # Historical inputs without a work binding safely waited.
                # Preserve that decoder without weakening complete ordinary
                # work: its missing binding still fails session validation.
                if route is LoopXTurnRoute.REPLAN_REQUIRED or not current:
                    route = LoopXTurnRoute.BLOCKED
            elif (session_scope != "agent" and not (
                settlement_identity.request_subject is not None and iteration_context_policy == "fresh"
            )):
                route = LoopXTurnRoute.BLOCKED
    _validate_agent_session_scope(
        native_thread_resume=native_thread_resume,
        session_scope=session_scope,
        current=current,
        projection=projection,
        contract_error=contract_error,
        selected_todo=selected_todo,
        identity_error=identity_error,
        settlement_identity=settlement_identity,
        envelope=envelope,
    )
    lineage = _turn_lineage(envelope, work_contract=supplied if current else _ABSENT_WORK_CONTRACT,
        projection=projection,
        settlement_identity=settlement_identity)
    session, session_error = _session_plan(
        route=route,
        lineage=lineage,
        session_binding=session_binding,
        iteration_context_policy=iteration_context_policy,
        session_scope=session_scope,
    )
    if session_error:
        route = LoopXTurnRoute.CONTRACT_ERROR
    session_error = identity_error or session_error
    would_invoke_host = route in {
        LoopXTurnRoute.READY_FOR_HOST,
        LoopXTurnRoute.REPAIR_REQUIRED,
        LoopXTurnRoute.REPLAN_REQUIRED,
    }
    raw_child_operations = (
        _child_host_operations(envelope, host=host) if would_invoke_host else []
    )
    context_projection = execution_context.projection()
    transaction = build_loopx_turn_transaction_plan(
        planned=would_invoke_host,
        lineage=lineage,
        host=host,
        execution_mode=execution_mode,
        scheduler_owner=str(context_projection.get("scheduler_owner") or ""),
        session_action=str(session.get("action") or "none"),
        turn_instance_id=(turn_instance_id if turn_instance_id is not None else
                          (settlement_identity.turn_instance_id if settlement_identity else None)),
        goal_ref=goal_ref,
        settlement_identity=settlement_identity,
    )
    execution_topology = build_subagent_execution_topology(
        turn_envelope=envelope,
        child_operations=raw_child_operations,
        turn_key=str(transaction.get("turn_key") or ""),
        source_state_ref=str(
            projection.get("action_source_hash") if current else
            _mapping(envelope.get("action_signature")).get("source_hash") or ""
        ),
    )
    child_operations = bind_child_operations_to_topology(
        raw_child_operations,
        execution_topology,
    )
    child_operations = _bind_host_child_operations(child_operations)
    payload = {
        "ok": route is not LoopXTurnRoute.CONTRACT_ERROR,
        "schema_version": COMPLETE_TURN_PLAN_SCHEMA_VERSION if current else LOOPX_TURN_PLAN_SCHEMA_VERSION,
        "mode": "plan",
        "host": {
            "kind": host,
            "execution_mode": execution_mode,
            "scheduler_owner": context_projection.get("scheduler_owner"),
            "explicit_isolation": execution_mode == "isolated-headless",
        },
        "scheduler_execution_context": context_projection,
        "session": session,
        "route": _project_turn_plan_route(
            route, effective_action=envelope.get("effective_action"), would_invoke_host=would_invoke_host,
            selected_todo=selected_todo, projection=projection,
        ),
        "transaction": transaction,
        "effects": {
            "host_invoked": False,
            "state_written": False,
            "scheduler_acknowledged": False,
            "quota_spent": False,
        },
        "boundary": {
            "read_only": True,
            "requires_explicit_execute_surface": True,
            **({} if current else {"preserves_turn_envelope": True}),
            "opaque_session_handle_omitted": True,
        },
        **(
            {"error": contract_error or session_error or "; ".join(execution_context.errors)}
            if contract_error or session_error or not execution_context.ok
            else {}
        ),
    }
    if current:
        payload.update(work_contract=supplied, source_decision_hash=projection["source_decision_hash"])
        for key in ("inspection_paths", "selected_work_basis"):
            if key in projection:
                payload[f"_{key}"] = projection[key]
    else:
        payload["turn_envelope"] = envelope
    if child_operations:
        payload["child_operations"] = child_operations
        context = envelope_agent_context(
            envelope,
            phase="before_delegate",
            observations={"child_count": len(child_operations)},
        )
        if context is not None:
            payload["delegation_context"] = context
    if execution_topology:
        payload["subagent_execution_topology"] = execution_topology
    if goal_ref is not None:
        payload["goal_ref"] = dict(goal_ref)
    if route is LoopXTurnRoute.CAPABILITY_ACTION_REQUIRED:
        payload["capability_action"] = {
            "status": "required",
            "intent": _mapping(_mapping(envelope.get("action")).get("capability_intent")),
            "executed": False,
            "execution_owner": "capability_adapter",
            "reason": "Use the capability-owned command and its receipt before planning a host turn.",
        }
    return payload
