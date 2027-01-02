"""Shared signed request and candidate conversion for governed Turn adapters.

Adapters execute work; this conversion does not grant authority, validate the
artifact or spend quota independently of outer settlement. Models may update authorized LoopX CLI state aligned with `loopx quota`, while the Turn executor reconciles settlement
boundaries. DSH and optional cloud hosts share this exact result contract.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import re
from typing import Any, cast

from ..content_digest import BARE_SHA256_PATTERN
from ..quota.execution_prompt_rules import (
    ADMITTED_TASK_SCOPE_RULE,
    GOAL_ACCEPTANCE_READ_RULE as GOAL_ACCEPTANCE_READ_RULE,
    HOST_RESULT_VISION_DELTA_GUIDANCE as HOST_RESULT_VISION_DELTA_GUIDANCE,
    OUTER_EXECUTOR_EFFECT_BOUNDARY_RULE as OUTER_EXECUTOR_EFFECT_BOUNDARY_RULE,
    PUBLIC_SAFE_HOST_RESULT_EVIDENCE_GUIDANCE as PUBLIC_SAFE_HOST_RESULT_EVIDENCE_GUIDANCE,
    TURN_EXECUTION_BOUNDARY_RULE as TURN_EXECUTION_BOUNDARY_RULE,
    WORK_CONTEXT_UNAVAILABLE_RULE,
    WORKFLOW_SKILLS_ROUTING_RULE as WORKFLOW_SKILLS_ROUTING_RULE,
    build_structured_result_schema_rules,
    captured_context_read_instruction as captured_context_read_instruction,
    detail_read_boundary_instruction,
    goal_acceptance_prompt_instruction as goal_acceptance_prompt_instruction,
    ordinary_work_segment_instruction as ordinary_work_segment_instruction,
    replan_prompt_instruction as replan_prompt_instruction,
)
from ..quota.turn_envelope import (
    COMPLETE_TURN_HOST_REQUEST_SCHEMA as COMPLETE_TURN_HOST_REQUEST_SCHEMA,
    LOOPX_TURN_HOST_REQUEST_SCHEMA as LOOPX_TURN_HOST_REQUEST_SCHEMA,
    assert_turn_envelope_consumer_version, turn_envelope_action_signature_document,
    COMPLETE_TURN_PLAN_SCHEMA_VERSION, captured_turn_host_input, complete_turn_host_source,
    projected_host_model_input, turn_host_source_check_wire, turn_plan_host_source,
    assert_turn_host_request_version as assert_turn_host_request_version,
)
from .driver import selected_turn_todo
from ..capability_hooks import host_context_projection, project_turn_context
from ..runtime.tcp_pool import encode_rpc_json
from . import subagent_execution_topology as subagent
from .journal_store import TURN_KEY_RE
from .transaction import LOOPX_TURN_RESULT_SCHEMA_VERSION, TRANSACTION_PHASES

LOOPX_TURN_HOST_REQUEST_SCHEMA_VERSION = LOOPX_TURN_HOST_REQUEST_SCHEMA
LOOPX_TURN_RESULT_SCHEMA = LOOPX_TURN_RESULT_SCHEMA_VERSION
COMPLETED_PHASES = ["host_execute", "typed_result"]

HOST_RESULT_EVIDENCE_LIMITS = {
    "work_evidence": (8, 240, 1_200),
    "validation_evidence": (8, 240, 1_200),
}
REQUIRED_HOST_RESULT_EVIDENCE_FIELDS = ("work_evidence",)

ACCEPTED_RESULT_KINDS = {
    "validated_progress",
    "repair_required",
    "replan_required",
    "user_action_required",
    "wait",
    "iteration_failed",
}
MATERIAL_KINDS = {"validated_progress", "repair_required", "replan_required"}

TEXT_LIMITS = {
    "classification": 120,
    "recommended_action": 1_200,
    "next_action": 1_200,
    "vision_unchanged_reason": 240,
    "summary": 400,
}

def build_loopx_turn_host_request(plan: Mapping[str, Any]) -> dict[str, Any]:
    """Deliver the plan's original source; decode saved v0 plans as recorded."""
    return _complete_loopx_turn_host_request(_assemble_loopx_turn_host_request(plan))


def _assemble_loopx_turn_host_request(plan: Mapping[str, Any]) -> dict[str, Any]:
    boundary = plan.get("boundary")
    if isinstance(boundary, Mapping) and boundary.get("inspection_only") is True:
        raise ValueError("LoopX Turn CLI inspection requires the explicit run-once execution surface")
    transaction = (
        plan.get("transaction") if isinstance(plan.get("transaction"), dict) else {}
    )
    turn_key = str(transaction.get("turn_key") or "")
    if not TURN_KEY_RE.fullmatch(turn_key):
        raise ValueError("LoopX Turn plan has no valid transaction turn_key")
    route = plan.get("route") if isinstance(plan.get("route"), dict) else {}
    if route.get("would_invoke_host") is not True:
        raise ValueError(str(plan.get("error") or "LoopX Turn route is not host executable"))
    request = {
        "schema_version": LOOPX_TURN_HOST_REQUEST_SCHEMA_VERSION,
        "turn_key": turn_key,
        "route": route.get("kind"),
        "session": plan.get("session"),
        "turn_envelope": plan.get("turn_envelope"),
        "result_contract": {
            "schema_version": LOOPX_TURN_RESULT_SCHEMA_VERSION,
            "completed_phases": list(TRANSACTION_PHASES[:2]),
            "stdout": "one public-safe JSON object",
        },
    }
    if plan.get("schema_version") == COMPLETE_TURN_PLAN_SCHEMA_VERSION:
        request.pop("turn_envelope")
        request.update(turn_plan_host_source(plan))
    if "work_contract" in plan:
        # Presence selects the current reader, including malformed values.
        # The checked source below must refuse them, never select legacy input.
        contract = plan["work_contract"]
        request["work_contract"] = dict(contract) if isinstance(contract, Mapping) else contract
    goal_ref = plan.get("goal_ref")
    if isinstance(goal_ref, Mapping):
        request["goal_ref"] = dict(goal_ref)
    request.update(project_turn_context(plan))
    request.update(subagent.subagent_host_request_projection(plan))
    launch_bound = plan.get("spend_launch_bound")
    if launch_bound is not None:
        request["spend_launch_bound"] = _checked_spend_launch_bound(launch_bound)
    from ...extensions.codex_native_child import configured_native_child_limit

    if configured_native_child_limit(request) is not None:
        request["turn_instance_id"] = transaction.get("turn_instance_id") or turn_key
    handoff_orientation = plan.get("executor_handoff_orientation")
    if isinstance(handoff_orientation, str) and handoff_orientation.strip():
        request["executor_handoff_orientation"] = handoff_orientation.strip()
    return request


SPEND_LAUNCH_BOUND_UNITS = {"tokens", "usd"}
SPEND_LAUNCH_BOUND_READBACK_FIELD = "spend_launch_bound_readback"


def spend_launch_bound_result_fields(plan: Mapping[str, Any]) -> set[str]:
    """Allow the readback echo only for a launch that applied a bound.

    An unguarded turn keeps the pre-guard result wire, so the extra field is
    rejected there instead of being accepted as an always-known field.
    """
    if isinstance(plan.get("spend_launch_bound"), Mapping):
        return {SPEND_LAUNCH_BOUND_READBACK_FIELD}
    return set()


def spend_launch_bound_readback_errors(
    plan: Mapping[str, Any], result: Mapping[str, Any],
) -> list[str]:
    """Reject a Host result that does not echo the bound this launch applied."""
    launch_bound = plan.get("spend_launch_bound")
    if not isinstance(launch_bound, Mapping):
        return []
    expected = launch_bound.get("readback_id")
    echo = result.get(SPEND_LAUNCH_BOUND_READBACK_FIELD)
    if isinstance(echo, str) and isinstance(expected, str) and expected and echo == expected:
        return []
    return ["host result does not read back the applied spend_launch_bound"]


def _checked_spend_launch_bound(value: Any) -> dict[str, Any]:
    """Copy the launcher's executable bound onto the exact Host request.

    Only a mapping with a known unit, a positive amount and non-empty
    provenance/readback ids travels; a malformed plan fails closed instead of
    sending the Host a budget it cannot honour.
    """
    if not isinstance(value, Mapping):
        raise ValueError("LoopX Turn plan has an invalid spend_launch_bound")
    unit = value.get("unit")
    amount = value.get("amount")
    source = value.get("source")
    readback_id = value.get("readback_id")
    if unit not in SPEND_LAUNCH_BOUND_UNITS:
        raise ValueError("LoopX Turn spend_launch_bound has an unknown unit")
    if isinstance(amount, bool) or not isinstance(amount, (int, float)) or amount <= 0:
        raise ValueError("LoopX Turn spend_launch_bound amount must be positive")
    if unit == "tokens" and float(amount) != int(amount):
        raise ValueError("LoopX Turn spend_launch_bound tokens must be whole")
    for name, item in (("source", source), ("readback_id", readback_id)):
        if not isinstance(item, str) or not item.strip():
            raise ValueError(f"LoopX Turn spend_launch_bound {name} is missing")
    return {
        "unit": unit,
        "amount": int(amount) if unit == "tokens" else float(amount),
        "source": source,
        "readback_id": readback_id,
    }


def _complete_loopx_turn_host_request(request: dict[str, Any]) -> dict[str, Any]:
    if "work_contract" in request:
        return complete_host_input(request)
    return request


class TurnHostReplayRequest:
    """Reuse one verified source only within an explicit terminal replay."""

    def __init__(self, *, explicit_replay: bool) -> None:
        self.explicit_replay = explicit_replay
        self.checked_wire: bytes | None = None

    def initial(self, plan: Mapping[str, Any]) -> dict[str, Any]:
        if not self.explicit_replay or plan.get("schema_version") != COMPLETE_TURN_PLAN_SCHEMA_VERSION:
            return build_loopx_turn_host_request(plan)
        # Do not retain caller-owned nested mappings as the checked source.
        request = deepcopy(_assemble_loopx_turn_host_request(plan))
        wire = encode_rpc_json(turn_host_source_check_wire(request, operation="host_context"))
        checked = _complete_loopx_turn_host_request(request)
        self.checked_wire = wire
        return checked

    def recorded(self, plan: Mapping[str, Any], *, journal_status: object) -> dict[str, Any]:
        if (
            journal_status not in ("stopped", "committed")
            or self.checked_wire is None
            or plan.get("schema_version") != COMPLETE_TURN_PLAN_SCHEMA_VERSION
        ):
            return build_loopx_turn_host_request(plan)
        # Assemble under the journal lock, keeping the live context projection.
        request = _assemble_loopx_turn_host_request(plan)
        assert_turn_host_request_version(request)
        wire = turn_host_source_check_wire(request, operation="host_context")
        if encode_rpc_json(wire) == self.checked_wire:
            return captured_turn_host_input(request)
        return _complete_loopx_turn_host_request(request)


def validate_turn_preview_request(
    plan: Mapping[str, Any], transaction: Mapping[str, Any], *,
    resume_existing_turn: bool,
    role_write_scope: Callable[[Mapping[str, Any]], str | None] | None,
) -> None:
    route = plan.get("route")
    boundary = plan.get("boundary")
    turn_key = transaction.get("turn_key")
    if (
        not resume_existing_turn and role_write_scope is not None
        and plan.get("ok") is True
        and isinstance(boundary, Mapping) and boundary.get("inspection_only") is not True
        and isinstance(turn_key, str) and TURN_KEY_RE.fullmatch(turn_key) is not None
        and isinstance(route, Mapping) and route.get("kind") in ("blocked", "wait")
        and route.get("would_invoke_host") is False and route.get("selected_todo") is None
    ):
        return
    request = TurnHostReplayRequest(explicit_replay=False).initial(plan)
    if role_write_scope is not None and isinstance(route, Mapping) and route.get("would_invoke_host") is True:
        complete_turn_host_source(request, required_write_scope=role_write_scope(request))


def _bounded(value: Any, *, limit: int) -> str:
    text = str(value or "").strip()
    if len(text) > limit:
        return text[: limit - 3].rstrip() + "..."
    return text


def _mapping(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}


def _canonical_hash(value: Any) -> str:
    encoded = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return "sha256:" + sha256(encoded).hexdigest()


def execution_profile_present(request: Mapping[str, Any]) -> bool:
    """Read result evidence applicability from the checked admitted source.

    An omitted complete contract retains historical capsule decoding; an invalid
    supplied contract never falls back. Schema and candidate adapters share this
    read, while evidence content validation stays with the result executor.
    """
    checked = complete_turn_host_source(request, operation="host_context")
    if checked is not None:
        return cast(bool, checked["execution_profile_present"])
    envelope = _mapping(request.get("turn_envelope"))
    decision = _mapping(envelope.get("contract_capsule"))
    profile = decision.get("execution_profile")
    return isinstance(profile, Mapping) and bool(profile)


def complete_host_input(request: Mapping[str, Any]) -> dict[str, Any] | None:
    """Transport the complete contract plus original material-reader metadata.

    The TypeScript owner validates identity and integrity. This adapter never
    compacts decision facts or derives a second model-facing authority view.
    Historical requests without a complete contract retain their old decoder.
    """
    if complete_turn_host_source(request, operation="host_context") is None:
        return None
    return captured_turn_host_input(request)


def extract_turn_work_identity(request: Mapping[str, Any]) -> dict[str, Any]:
    """Read tool binding from the same dispatch owner without copying authority.

    Complete input uses the selected-work owner. Historical requests keep raw
    identity values so provider string/NUL checks retain their original meaning.
    This read grants no tool or work permission.
    """
    try:
        checked = complete_turn_host_source(request, operation="host_dispatch_context")
    except RuntimeError as exc:
        raise ValueError("complete Turn contract rejected") from exc
    if checked is not None:
        identity = checked["work_identity"]
        if not isinstance(identity, dict):
            raise RuntimeError("complete Turn work identity must be an object")
        return dict(identity)
    extract_turn_authority(request)
    envelope = _mapping(request.get("turn_envelope"))
    selected = _mapping(_mapping(envelope.get("action")).get("selected_todo"))
    return {"goal_id": envelope.get("goal_id"), "agent_id": envelope.get("agent_id"),
        "todo_id": selected.get("todo_id")}


def extract_turn_authority(
    request: Mapping[str, Any], *, include_session_lineage: bool = False,
) -> dict[str, Any]:
    """Use the complete source; decode the old layout for historical input only."""

    try:
        checked = complete_turn_host_source(request, operation="host_dispatch_context",
                                        include_session_lineage=include_session_lineage,
                                        include_model_context=True)
    except RuntimeError as exc:
        raise ValueError("complete Turn contract rejected") from exc
    if checked is not None:
        primary_action = checked["primary_action"]
        if not isinstance(primary_action, str) or not primary_action.strip():
            raise ValueError("signed TurnEnvelope has no primary_action")
        # Keep the old detached authority value without echoing its complete
        # bytes through the checked-source RPC.
        decision = deepcopy(_mapping(request["work_contract"]))
        orientation = request.get("executor_handoff_orientation")
        return {**decision, "primary_action": primary_action,
            "execution_profile": _mapping(decision.get("execution_profile")),
            "replan_action_packet": decision.get("replan_action_packet") if checked["replan_admitted"] else None,
            "_ordinary_work_segment_guidance": checked.get("ordinary_work_segment_guidance") is True,
            "_owner_blocker_guidance": checked.get("owner_blocker_guidance") is True,
            "_work_identity": dict(checked["work_identity"]),
            **({"_session_lineage": dict(checked["session_lineage"])} if include_session_lineage else {}),
            **({"_executor_handoff_orientation": orientation.strip()}
               if isinstance(orientation, str) and orientation.strip() else {}),
            "_model_input": projected_host_model_input(request, checked)}

    envelope = _mapping(request.get("turn_envelope"))
    signature = _mapping(envelope.get("action_signature"))
    assert_turn_envelope_consumer_version(envelope)
    source_hash = str(signature.get("source_hash") or "")
    envelope_hash = str(signature.get("envelope_hash") or "")
    computed_envelope_hash = _canonical_hash(
        turn_envelope_action_signature_document(envelope)
    )
    if (
        signature.get("matches") is not True
        or not source_hash
        or source_hash != envelope_hash
        or envelope_hash != computed_envelope_hash
    ):
        raise ValueError("TurnEnvelope action signature is missing or does not match")

    action = _mapping(envelope.get("action"))
    detail = _mapping(envelope.get("detail_ref"))
    staged = _mapping(detail.get("replan_action_packet")).get("review") or _mapping(envelope.get("replan_action_packet")).get("review")
    primary_action = action.get("primary_action")
    if not isinstance(primary_action, str) or not primary_action.strip():
        raise ValueError("signed TurnEnvelope has no primary_action")

    boundary = _mapping(envelope.get("boundary"))
    required_reads = envelope.get("required_reads")
    write_scope = boundary.get("write_scope")
    authority = {
        "primary_action": primary_action,
        "required_reads": list(required_reads) if isinstance(required_reads, list) else [],
        "write_scope": list(write_scope) if isinstance(write_scope, list) else [],
        "workspace_guard": _mapping(boundary.get("workspace_guard")),
    }
    # Preserve signed decision facts, including explicit false/null values.
    # They describe the admitted Turn; this adapter never re-decides admission.
    for field in ("agent_id", "decision", "should_run", "effective_action", "state"):
        if field in envelope:
            authority[field] = envelope[field]
    # Keep decision flags and registered choices alongside the relocated task.
    # recommended_action is a bounded display fallback and can retain an older
    # recommendation; it must not compete with the signed primary_action.
    remaining_action = {key: value for key, value in action.items()
        if key not in {"primary_action", "recommended_action", "selected_todo", "core_goal", "planning_horizon", "acceptance_index"}}
    if remaining_action:
        authority["action"] = remaining_action
    # Keep the established scope/workspace aliases once, and transport every
    # remaining signed restriction rather than rebuilding policy in this IO adapter.
    remaining_boundary = {
        key: value for key, value in boundary.items()
        if key not in {"write_scope", "workspace_guard"}
    }
    if remaining_boundary:
        authority["boundary"] = remaining_boundary
    # These signed obligations apply to ordinary work as well as staged replan.
    # Forward the existing projection; transport must not decide which policy
    # is relevant from the presence of a replan reader.
    for field in ("user", "execution_policy", "scheduler", "response_plan", "task_orchestration_contract"):
        if envelope.get(field) is not None:
            authority[field] = envelope[field]
    if isinstance(envelope.get("work_context"), Mapping):
        authority["work_context"] = dict(envelope["work_context"])
    selected = selected_turn_todo(envelope)
    if selected:
        # Both the declaration and a possible exact-text alias are signed.
        # Do not replace a complete task with the shorter primary-action label.
        if selected.get("text_ref") == "action.recommended_action":
            selected = {**selected, "text": action.get("recommended_action")}
            selected.pop("text_ref")
        authority["selected_todo"] = selected
    capsule = _mapping(envelope.get("contract_capsule"))
    for field in ("unavailable_context", "vision_continuation_audit", "execution_profile"):
        value = _mapping(capsule.get(field))
        if value:
            authority[field] = value
    # Ordinary execution needs the same work/continuation obligations as replan.
    # Keep their signed source data; this adapter must not classify or execute it.
    remaining_capsule = {key: value for key, value in capsule.items() if key not in authority}
    if remaining_capsule:
        authority["contract_capsule"] = remaining_capsule
    context = _mapping(envelope.get("agent_context"))
    if context:
        authority["agent_context"] = context
    replan = _mapping(envelope.get("replan_action_packet"))
    if replan:
        authority["replan_action_packet"] = _mapping(detail.get("replan_action_packet")) or replan
    # Captured review owns these facts, including changed dependencies and
    # priorities. Keep the signed envelope intact for the executor; do not send
    # a second copy ahead of the mandatory immutable review read.
    for field in (() if staged else ("core_goal", "planning_horizon", "acceptance_index")):
        detail_value = detail.get(field, action.get(field))
        if detail_value is not None:
            authority[field] = detail_value
    horizon = _mapping(authority.get("planning_horizon"))
    if horizon:
        # Relocate only the envelope's registered aliases after flattening its
        # action into Host authority. Never rewrite arbitrary source prose.
        if horizon.get("core_goal_ref") == "$.action.core_goal":
            horizon["core_goal_ref"] = "$.core_goal"
        if isinstance(horizon.get("work_items"), list):
            horizon["work_items"] = [
                {**item, "text_ref": "$.selected_todo.text"}
                if isinstance(item, Mapping) and item.get("text_ref") in {
                    "$.action.selected_todo.text", "$.action.recommended_action"}
                else item for item in horizon["work_items"]
            ]
        authority["planning_horizon"] = horizon
    if detail or context.get("detail_ref") or replan or authority.get("vision_continuation_audit") or horizon:
        # Replan/acceptance evidence and historical capability references need
        # the saved observation's route and hash. Native capture validation owns
        # its binding.
        authority["detail_ref"] = {key: value for key, value in detail.items()
            if key not in {"replan_action_packet", "replan_read_argv", "core_goal", "planning_horizon", "acceptance_index"}}
        authority["action_signature"] = signature
    authority.update(host_context_projection(request))
    retry_remediation = request.get("retry_remediation")
    if isinstance(retry_remediation, str) and retry_remediation.strip():
        authority["retry_remediation"] = retry_remediation.strip()
    orientation = request.get("executor_handoff_orientation")
    if isinstance(orientation, str) and orientation.strip():
        authority["_executor_handoff_orientation"] = orientation.strip()
    return authority


def extract_action_text(request: Mapping[str, Any]) -> str:
    """Return the bounded, control-plane-authored task body for the host."""

    return str(extract_turn_authority(request)["primary_action"])


def render_dsh_host_prompt(request: Mapping[str, Any]) -> str | None:
    """Render the exact prompt delivered by run_dsh_host when measurable pre-launch."""
    if "work_contract" not in request:
        return None
    return render_prompt(extract_turn_authority(request))


def render_prompt(
    authority: Mapping[str, Any], *, allow_completion: bool = False, detail_read_instruction: str | None = None,
    deliver_model_input: Callable[[str, Mapping[str, Any], str], str] | None = None,
    inline_provenance_note: bool = False,
) -> str:
    """Wrap one signed Turn authority packet in a typed JSON result request.

    The host owns execution. The final assistant message is the only channel this
    adapter reads back as a typed candidate; it stays public-safe and bounded.
    """

    model_input = authority.get("_model_input")
    raw_fold = model_input.get("semantic_unit_fold") if isinstance(model_input, Mapping) else None
    if isinstance(model_input, Mapping) and (
        isinstance(model_input.get("epoch_prefetch"), Mapping)
        or isinstance(raw_fold, Mapping)
    ):
        updated_model_input = dict(model_input)
        if isinstance(model_input.get("epoch_prefetch"), Mapping):
            from .epoch_prefetch import strip_internal_epoch_prefetch_audit_fields

            updated_model_input["epoch_prefetch"] = strip_internal_epoch_prefetch_audit_fields(
                model_input["epoch_prefetch"]
            )
        if isinstance(raw_fold, Mapping):
            from .todo_unit_settlement import compact_semantic_unit_fold_wire_fields

            updated_model_input["semantic_unit_fold"] = (
                compact_semantic_unit_fold_wire_fields(raw_fold)
            )
        model_input = updated_model_input
    fold_instruction = ""
    if isinstance(raw_fold, Mapping):
        if raw_fold.get("operator") == "FoldToReceipt" and isinstance(raw_fold.get("replacement_text"), str):
            fold_instruction = f"Todo Semantic-Unit Fold Receipt:\n{raw_fold['replacement_text']}\n\n"
        elif raw_fold.get("operator") == "KeepRaw":
            fold_instruction = (
                f"Todo semantic-unit fold kept raw context intact (KeepRaw: reason={raw_fold.get('fallback_reason')}; "
                f"failure_facts={json.dumps(raw_fold.get('preserved_failure_facts', []), ensure_ascii=False, sort_keys=True)}; "
                f"open_obligations={json.dumps(raw_fold.get('preserved_open_obligations', []), ensure_ascii=False, sort_keys=True)}).\n\n"
            )
    authority_payload = (
        model_input
        if model_input is not None
        else {k: v for k, v in authority.items() if k != "_executor_handoff_orientation"}
    )
    authority_json = json.dumps(
        authority_payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    # extract_turn_authority carries Core's decision, including explicit None
    # when a different action won. Only detached inputs need a reader fallback.
    is_replan_turn = bool(authority.get("replan_action_packet"))
    if "replan_action_packet" not in authority and isinstance(model_input, Mapping):
        task_ctx = _mapping(model_input.get("task_context"))
        is_replan_turn = bool(
            _mapping(model_input.get("detail_ref")).get("replan_action_packet")
            or task_ctx.get("replan_action_packet") or task_ctx.get("autonomous_replan_obligation")
        )
    output_schema_rules = build_structured_result_schema_rules(
        allow_completion=allow_completion,
        has_execution_profile=bool(authority.get("execution_profile")),
        include_replan_rules=is_replan_turn,
    )
    raw_retry = (
        model_input.get("retry_remediation")
        if model_input is not None and model_input.get("retry_remediation")
        else authority.get("retry_remediation")
    )
    retry_text = f"{raw_retry.strip()}\n" if isinstance(raw_retry, str) and raw_retry.strip() else ""
    execution_rules = (
        "Respect workspace_guard, explicit approval requirements and stop conditions. "
        f"{TURN_EXECUTION_BOUNDARY_RULE}{ADMITTED_TASK_SCOPE_RULE}"
    )
    if model_input is not None:
        from ..todos.write_hint import worker_owner_blocker_instruction

        detail = _mapping(model_input.get("detail_ref"))
        work_segment = ordinary_work_segment_instruction(
            authority.get("_ordinary_work_segment_guidance") is True
        )
        owner_blocker = worker_owner_blocker_instruction(
            authority.get("_owner_blocker_guidance") is True
        )
        detail_boundary = detail_read_boundary_instruction(
            detail,
            override_instruction=detail_read_instruction,
            inline_provenance_note=inline_provenance_note,
        )
        effect_boundary_line = (
            f"{OUTER_EXECUTOR_EFFECT_BOUNDARY_RULE}\n"
            if OUTER_EXECUTOR_EFFECT_BOUNDARY_RULE not in detail_boundary
            else ""
        )
        # Keep static execution + JSON output-schema rules at the top as a 100%
        # deterministic cacheable prefix before any volatile per-turn payload.
        static_prefix = (
            "You are executing one bounded LoopX-governed work segment.\n"
            "Use task_context for the admitted work. The outer executor retains "
            "the complete original source and its control/effect instructions. Read "
            "interaction_contract.agent_channel.work_context and remaining required_reads "
            "before primary_action; do not repeat fulfilled reads. Read only missing details "
            "by their specific pointers. Perform work only "
            f"when its contract allows it. {execution_rules}\n"
            f"{WORK_CONTEXT_UNAVAILABLE_RULE}\n"
            f"{WORKFLOW_SKILLS_ROUTING_RULE}\n"
            f"{goal_acceptance_prompt_instruction(authority)}"
            "The selected Todo summary is not its full requirements, and Todo "
            "completion cannot close the Goal. Use execution_profile to size and "
            "qualify work, including artifact, validation, outcome and degradation rules.\n"
            + (f"{work_segment}\n" if work_segment else "")
            + (f"{owner_blocker}\n" if owner_blocker else "")
            + f"{detail_boundary}\n"
            + effect_boundary_line
            + (replan_prompt_instruction(detail, packet_path="detail_ref.replan_action_packet")
               if is_replan_turn else "")
            + "\n"
            + output_schema_rules
            + "\n\n"
        )
        handoff_orientation = str(
            authority.get("_executor_handoff_orientation")
            or authority.get("executor_handoff_orientation")
            or ""
        ).strip()
        orientation_prefix = f"{handoff_orientation}\n\n" if handoff_orientation else ""
        instructions = static_prefix + orientation_prefix + retry_text + fold_instruction
        full = f"{instructions}Turn request:\n{authority_json}"
        return deliver_model_input(instructions, model_input, full) if deliver_model_input else full

    context_instruction = (
        f"{WORK_CONTEXT_UNAVAILABLE_RULE} This grants no new permissions.\n"
        if authority.get("unavailable_context") else ""
    )
    planning_context_instruction = (
        "Read agent_context before planning; its guidance and facts grant no permissions. "
        "Only an agent_context.detail_ref requires capability detail: use detail_ref.full_decision "
        "only for the saved original observation identified by detail_ref.captured_decision, "
        "checking its Goal/Agent/Turn and source hash. Never re-enter quota admission for a detail read. "
        "Missing or invalid original evidence holds dependent planning until recovery; "
        "independent work retains its existing authority.\n"
        if authority.get("agent_context") else ""
    )
    replan_instruction = replan_prompt_instruction(authority)
    acceptance_instruction = goal_acceptance_prompt_instruction(authority)
    if acceptance_instruction:
        acceptance_instruction += (
            "Selected Todo completion alone cannot close the Goal. "
            "For additional acceptance or coverage evidence, use detail_ref.full_decision "
            "only for the saved original observation identified by detail_ref.captured_decision; "
            "check its Goal/Agent/Turn and action_signature.source_decision_hash. "
            "Never re-enter quota admission for a detail read. Missing or invalid evidence "
            "holds dependent closure; independent work retains its existing authority. "
            "You may update authorized LoopX Goal/Todo state directly as in loopx quota mode; "
            "return the semantic result so the outer Turn executor can reconcile Turn settlement. "
            "The audit grants no new authority.\n"
        )
    work_instruction = (
        "Use execution_profile to size and qualify the work, including its required "
        "artifact, validation, outcome and degradation rules. Return the work and "
        "validation evidence; you may update authorized LoopX Todo/project state directly "
        "as in loopx quota mode, while the outer Turn executor reconciles Turn settlement. "
        "The profile grants no new permissions.\n"
        if authority.get("execution_profile") else ""
    )
    input_prompt = (
        "You are executing one bounded LoopX-governed work segment.\n"
        "The JSON below is the complete host authority for this Turn. Execute "
        "primary_action only after reading work_context and any remaining required_reads. "
        "Do not repeat reads already fulfilled in work_context. "
        f"Do not infer authority from other prose. {execution_rules} "
        "Scheduler and response plans describe the surrounding Turn. "
        f"{OUTER_EXECUTOR_EFFECT_BOUNDARY_RULE} "
        f"{WORKFLOW_SKILLS_ROUTING_RULE} "
        "Return the semantic result so the outer Turn executor can reconcile settlement.\n\n"
        f"{context_instruction}"
        f"{planning_context_instruction}"
        f"{replan_instruction}"
        f"{acceptance_instruction}"
        f"{work_instruction}"
        f"{retry_text}"
        f"{fold_instruction}"
        f"Turn authority JSON:\n{authority_json}\n\n"
    )
    handoff_orientation = str(
        authority.get("_executor_handoff_orientation")
        or authority.get("executor_handoff_orientation")
        or ""
    ).strip()
    orientation_prefix = f"{handoff_orientation}\n\n" if handoff_orientation else ""
    return orientation_prefix + input_prompt + output_schema_rules


def _repair_minor_json_delimiters(raw: str) -> str | None:
    """Repair only unquoted trailing commas and <=2 extra terminal closers."""
    out: list[str] = []
    stack: list[str] = []
    in_str = False
    escaped = False
    n = len(raw)
    i = 0
    while i < n:
        ch = raw[i]
        if in_str:
            out.append(ch)
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_str = False
            i += 1
            continue
        if ch == '"':
            in_str = True
            out.append(ch)
        elif ch == ",":
            j = i + 1
            while j < n and raw[j] in " \t\r\n":
                j += 1
            if j >= n or raw[j] not in "}]":
                out.append(ch)
        elif ch in "{[":
            stack.append(ch)
            out.append(ch)
        elif ch in "}]":
            expected = ("}" if stack[-1] == "{" else "]") if stack else None
            if expected == ch:
                stack.pop()
                out.append(ch)
            else:
                tail = raw[i:]
                if not all(c in "}] \t\r\n" for c in tail):
                    return None
                tail_closers = [c for c in tail if c in "}]"]
                expected_closers = ["}" if o == "{" else "]" for o in reversed(stack)]
                if not (0 <= len(tail_closers) - len(expected_closers) <= 2):
                    return None
                pos = 0
                for ec in expected_closers:
                    while pos < len(tail_closers) and tail_closers[pos] != ec:
                        pos += 1
                    if pos >= len(tail_closers):
                        return None
                    pos += 1
                out.extend(expected_closers)
                stack.clear()
                break
        else:
            out.append(ch)
        i += 1
    if in_str or stack:
        return None
    return "".join(out)


def _looks_like_turn_result(candidate: Mapping[str, Any]) -> bool:
    """Distinguish a wrapped LoopX Turn result from incidental prose JSON."""
    return "result_kind" in candidate or candidate.get("schema_version") == LOOPX_TURN_RESULT_SCHEMA


def _try_parse_json_object(raw: str) -> dict[str, Any] | None:
    try:
        parsed, end = json.JSONDecoder().raw_decode(raw)
    except json.JSONDecodeError:
        pass
    else:
        if not isinstance(parsed, dict):
            return None
        if end == len(raw):
            return parsed
        # A host can repeat its final answer after a background tool exits.
        # Consume only exact copies of the entire Turn, never pick a winner.
        if _looks_like_turn_result(parsed):
            gaps = raw.split(raw[:end])
            if all(not gap.strip(" \t\r\n") for gap in gaps):
                return parsed
    repaired = _repair_minor_json_delimiters(raw)
    if repaired is None:
        return None
    try:
        parsed = json.loads(repaired)
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _unwrap_single_fence(value: str) -> str | None:
    lines = value.splitlines()
    if len(lines) < 2 or not lines[0].strip().startswith("```") or lines[-1].strip() != "```":
        return None
    inner_lines = lines[1:-1]
    if any(line.strip().startswith("```") for line in inner_lines):
        return None
    return "\n".join(inner_lines).strip()


def parse_model_json(text: str) -> dict[str, Any] | None:
    """Parse the host final assistant message as one JSON object.

    Exact JSON and single-fence replies are parsed verbatim so explicit
    contract errors remain diagnosable. When JSON is embedded in prose,
    ignore incidental inline snippets and select the last Turn result object.
    """
    value = text.strip()
    if not value:
        return None

    # Tier 1: whole-message JSON or a single fenced JSON block.
    if value.startswith("{"):
        return _try_parse_json_object(value)
    fenced = _unwrap_single_fence(value)
    if fenced is not None:
        return _try_parse_json_object(fenced) if fenced.startswith("{") else None

    # Tier 2: prose wrapping a Turn result JSON object (raw or fenced).
    decoder = json.JSONDecoder()
    matches: list[dict[str, Any]] = []
    idx = 0
    n = len(value)
    while idx < n:
        pos = value.find("{", idx)
        if pos == -1:
            break
        # Skip inline backtick-quoted examples inside technical prose.
        if pos > 0 and value[pos - 1] == "`":
            idx = pos + 1
            continue
        try:
            parsed, end_pos = decoder.raw_decode(value, pos)
        except json.JSONDecodeError:
            idx = pos + 1
            continue
        # Reject trailing stray closers (e.g. "}}}") so malformed JSON fails closed.
        if end_pos < n and value[end_pos] in "}]":
            idx = end_pos + 1
            continue
        if isinstance(parsed, dict) and _looks_like_turn_result(parsed):
            matches.append(parsed)
        idx = end_pos
    if matches:
        return matches[-1]

    # Fallback: minor delimiter repair on the last fenced block or outermost
    # object, still requiring Turn-result shape so prose snippets stay prose.
    for block in reversed(re.findall(r"```[^\n]*\n(.*?)```", value, flags=re.DOTALL)):
        body = block.strip()
        if body.startswith("{"):
            parsed = _try_parse_json_object(body)
            if parsed is not None and _looks_like_turn_result(parsed):
                return parsed
    start = value.find("{")
    end = value.rfind("}")
    if start != -1 and end > start and not (start > 0 and value[start - 1] == "`"):
        parsed = _try_parse_json_object(value[start : end + 1])
        if parsed is not None and _looks_like_turn_result(parsed):
            return parsed
    return None


def _complete_material_fields(
    result: dict[str, Any], candidate: Mapping[str, Any], kind: str,
) -> None:
    """Fill the required delivery fields of a material host candidate."""
    # Only omitted metadata gets the legacy defaults. Supplied values, including
    # null and invalid JSON types, belong to the existing executor validators.
    result["delivery_batch_scale"] = candidate.get("delivery_batch_scale", "single_surface")
    result["delivery_outcome"] = candidate.get("delivery_outcome", "outcome_progress")
    # Preserve sparse legacy candidates; the executor validates both supplied
    # fields and these aliases against the same result contract.
    if "recommended_action" not in result:
        result["recommended_action"] = result.get("next_action") or result.get("classification") or kind
    if "next_action" not in result:
        result["next_action"] = result.get("recommended_action")
    if "classification" not in result:
        result["classification"] = kind


def stopped_result_reason(journal: Mapping[str, Any], receipt: Mapping[str, Any]) -> str | None:
    """Read a generated fallback only on the original stopped Turn, never from prose."""
    host = journal.get("host_result")
    if (journal.get("status") != "stopped" or journal.get("result_kind") != "wait"
            or journal.get("receipt") != receipt or not isinstance(host, Mapping)
            or host.get("schema_version") != LOOPX_TURN_RESULT_SCHEMA_VERSION
            or host.get("turn_key") != receipt.get("turn_key") or host.get("result_kind") != "wait"):
        return None
    reason = host.get("classification")
    if "summary" not in host and "recommended_action" not in host and reason in (
        "no_typed_host_result", "unsupported_host_result_kind", "missing_host_execution_evidence",
    ):
        return str(reason)
    return "wait"


def build_result(
    request: Mapping[str, Any],
    candidate: Mapping[str, Any] | None,
    *,
    fallback_reason: str = "",
    host_name: str = "Host",
    allow_completion: bool = False,
) -> dict[str, Any]:
    """Shape a host model result block into a valid loopx_turn_result_v0."""

    turn_key = str(request.get("turn_key") or "")
    # Omitted keys inherit the dispatch. Keep a conflict invalid for the executor
    # without forwarding an untrusted key to receipt or correction lookups.
    if candidate is not None and candidate.get("turn_key", turn_key) != turn_key:
        turn_key = ""
    if candidate is None:
        # Fail closed: no typed material claim means a stop, never fabricated
        # progress. This spends no quota.
        return {
            "schema_version": LOOPX_TURN_RESULT_SCHEMA,
            "turn_key": turn_key,
            "result_kind": "wait",
            "completed_phases": list(COMPLETED_PHASES),
            "classification": "no_typed_host_result",
            "next_action": _bounded(
                fallback_reason
                or f"{host_name} returned no typed JSON result; rerun or inspect the host session.",
                limit=TEXT_LIMITS["next_action"],
            ),
            "vision_unchanged_reason": _bounded(
                "host adapter could not confirm a material change",
                limit=TEXT_LIMITS["vision_unchanged_reason"],
            ),
        }

    # A finite-task host may expose the kernel's existing completion result.
    # Default transports retain their old vocabulary and prompt byte-for-byte;
    # this option grants no lifecycle authority or validator exemption.
    material_kinds = MATERIAL_KINDS | ({"validated_completion"} if allow_completion else set())
    accepted_kinds = ACCEPTED_RESULT_KINDS | ({"validated_completion"} if allow_completion else set())
    kind = str(candidate.get("result_kind") or "").strip()
    if kind not in accepted_kinds:
        return {
            "schema_version": LOOPX_TURN_RESULT_SCHEMA,
            "turn_key": turn_key,
            "result_kind": "wait",
            "completed_phases": list(COMPLETED_PHASES),
            "classification": "unsupported_host_result_kind",
            "next_action": _bounded(
                fallback_reason
                or f"{host_name} returned unsupported result_kind "
                + repr(kind) + ".",
                limit=TEXT_LIMITS["next_action"],
            ),
            "vision_unchanged_reason": _bounded(
                "host adapter could not accept the returned result kind",
                limit=TEXT_LIMITS["vision_unchanged_reason"],
            ),
        }
    if kind in material_kinds and execution_profile_present(request):
        missing_evidence = [
            field for field in REQUIRED_HOST_RESULT_EVIDENCE_FIELDS
            if field not in candidate
        ]
        if missing_evidence:
            return {
                "schema_version": LOOPX_TURN_RESULT_SCHEMA,
                "turn_key": turn_key,
                "result_kind": "wait",
                "completed_phases": list(COMPLETED_PHASES),
                "classification": "missing_host_execution_evidence",
                "next_action": _bounded(
                    f"{host_name} returned a material result without required "
                    + " and ".join(missing_evidence)
                    + "; rerun with typed public-safe work evidence.",
                    limit=TEXT_LIMITS["next_action"],
                ),
                "vision_unchanged_reason": _bounded(
                    "host adapter could not accept material work without typed evidence",
                    limit=TEXT_LIMITS["vision_unchanged_reason"],
                ),
            }
    result: dict[str, Any] = {
        "schema_version": LOOPX_TURN_RESULT_SCHEMA,
        "turn_key": turn_key,
        "result_kind": kind,
        "completed_phases": list(COMPLETED_PHASES),
    }
    for field in TEXT_LIMITS:
        if field == "vision_unchanged_reason":
            continue
        value = candidate.get(field)
        # The executor must see an over-limit candidate and reject it. Clipping
        # can remove a trailing constraint and turn invalid input into a valid
        # but semantically different next action or progress claim.
        text = value.strip() if isinstance(value, str) else value
        if text or (value is not None and not isinstance(value, str)):
            result[field] = text
    if kind in material_kinds:
        _complete_material_fields(result, candidate, kind)
    for field in ("path_delta_mode", "agent_vision_json", "progress_observation_json", "replan_successor_json", "resume_when"):
        if field in candidate:
            # Preserve the structured executor input verbatim. The executor
            # owns type, size, JSON and semantic validation.
            result[field] = candidate[field]
    raw_capability_fields = request.get("capability_result_fields") if isinstance(request, Mapping) else None
    if isinstance(raw_capability_fields, Mapping):
        for field_name in sorted(str(field) for field in raw_capability_fields):
            if field_name in candidate:
                # Preserve optional values verbatim for the owning validator.
                result[field_name] = candidate[field_name]
    for field in HOST_RESULT_EVIDENCE_LIMITS:
        if field in candidate:
            # Preserve the bounded evidence value for the executor's typed
            # validation and durable host-result readback.
            result[field] = candidate[field]

    has_path_delta = "path_delta_mode" in candidate or "agent_vision_json" in candidate
    unchanged_reason = candidate.get("vision_unchanged_reason")
    if unchanged_reason is not None and not isinstance(unchanged_reason, str):
        result["vision_unchanged_reason"] = unchanged_reason
    elif unchanged_reason:
        result["vision_unchanged_reason"] = unchanged_reason.strip()
    elif not has_path_delta:
        # Keep the legacy material-without-packet behavior for older hosts.
        result["vision_unchanged_reason"] = _bounded(
            "host reported material work without a goal vision replan packet"
            if kind in material_kinds
            else "host reported no material change",
            limit=TEXT_LIMITS["vision_unchanged_reason"],
        )
    return result


HOST_RESULT_RESUME_WHEN_MAX_CHARS = 240


def normalize_stop_host_resume_when(
    raw: Any,
    *,
    allowed: bool,
    errors: list[str],
) -> str | None:
    """Validate and normalize optional Core resume_when on wait/user_action_required stops."""
    if not isinstance(raw, str):
        errors.append("resume_when must be a string")
        return None
    trimmed = raw.strip()
    if not trimmed:
        return None
    if not allowed:
        errors.append(
            "resume_when is only allowed for wait or user_action_required stop results"
        )
        return None
    if len(trimmed) > HOST_RESULT_RESUME_WHEN_MAX_CHARS:
        errors.append(
            f"resume_when must contain at most {HOST_RESULT_RESUME_WHEN_MAX_CHARS} characters"
        )
        return None
    from ...authority import validate_public_safe_text
    from ..todos.contract import normalize_supported_todo_resume_when

    try:
        validate_public_safe_text("host_result.resume_when", trimmed)
    except ValueError as exc:
        errors.append(str(exc))
        return None
    normalized = normalize_supported_todo_resume_when(trimmed)
    if normalized is None:
        errors.append(
            "resume_when must be a valid Core resume condition "
            "(resume_at:<ISO>, pr_merged:<owner/repo#N>, todo_done:<todo_id>, "
            "monitor_changed:<target_key>, or capacity_available:<key>)"
        )
        return None
    return normalized


def split_evidence_text_chunks(text: str, max_item_chars: int) -> list[str]:
    """Split a normalized evidence string cleanly at natural boundaries."""
    if len(text) <= max_item_chars:
        return [text]
    chunks, rest, delimiters = [], text, ("; ", ". ", "；", "。", ", ", "，", " ")
    while len(rest) > max_item_chars:
        split_at, matched = next(((p, d) for d in delimiters if (p := rest.rfind(d, 1, max_item_chars)) > 0), (-1, ""))
        if split_at <= 0:
            chunks.append(rest[:max_item_chars])
            rest = rest[max_item_chars:].lstrip()
        elif matched in ("；", "。", "，"):
            end = min(split_at + len(matched), max_item_chars)
            chunks.append(rest[:end].strip())
            rest = rest[end:].lstrip()
        else:
            head = rest[:split_at].rstrip()
            if matched == ". " and len(head) + 1 <= max_item_chars:
                head += "."
            chunks.append(head)
            rest = rest[split_at + len(matched):].lstrip()
    if rest:
        chunks.append(rest)
    return [c for c in chunks if c]


def append_bounded_ellipsis(text: str, limit: int) -> str:
    if limit <= 0:
        return ""
    if limit <= 3:
        return text[:limit]
    if len(text) + 3 <= limit and not text.endswith("..."):
        return text + "..."
    return (text[: max(1, limit - 3)].rstrip() or text[: max(1, limit - 3)]) + "..."


def redact_turn_detail(raw: object) -> str:
    """Remove private fragments before the caller applies its own size budget."""
    import re

    from ...public_safe_text import TEXT_OWNER_CATEGORIES, classify_private_text, find_public_safe_local_path

    text = str(raw or "").strip()
    # A path detector or an earlier Chat display mask may match only a
    # prefix. Omit that item before splitting, preserving adjacent checks.
    if find_public_safe_local_path(text) or "[local-path]" in text or re.search(r"\bfile:/(?!/)", text, re.I):
        return "<local-path-redacted>"
    if classify_private_text(text, categories=TEXT_OWNER_CATEGORIES, include_path_gaps=True):
        return "private diagnostic omitted"
    return text


def _prepare_public_safe_evidence_chunks(
    raw: object, *, field: str, max_items: int, max_item_chars: int,
) -> tuple[list[str], list[str]] | None:
    from ...authority import validate_public_safe_text

    if not isinstance(raw, list) or not raw or not all(isinstance(i, str) and i.strip() for i in raw):
        return None
    normalized_items: list[str] = []
    for idx, item in enumerate(raw):
        cleaned = " ".join(cast(str, item).split()).strip()
        if field == "validation_evidence":
            # Redact before splitting so a private fragment cannot straddle
            # chunks or cause the rest of the checks to lose their capture.
            cleaned = redact_turn_detail(cleaned)
        try:
            validate_public_safe_text(f"host_result.{field}[{idx}]", cleaned)
        except ValueError:
            return None
        normalized_items.append(cleaned)
    chunks = [c for item in normalized_items for c in split_evidence_text_chunks(item, max_item_chars)]
    if len(chunks) > max_items:
        merged: list[str] = []
        for chunk in chunks:
            if merged and len(merged[-1]) + 2 + len(chunk) <= max_item_chars:
                merged[-1] = f"{merged[-1]}; {chunk}"
            else:
                merged.append(chunk)
        chunks = merged
    return normalized_items, chunks


def _bound_evidence_chunks(
    chunks: list[str], *, max_items: int, max_item_chars: int, max_total_chars: int,
    recovery_sha256: str | None = None,
) -> list[str]:
    if len(chunks) <= max_items and sum(len(c) for c in chunks[:max_items]) <= max_total_chars:
        return list(chunks)
    candidates = chunks[:max_items]
    if recovery_sha256 and BARE_SHA256_PATTERN.fullmatch(recovery_sha256):
        suffix = f"... (sha256:{recovery_sha256})"
        if len(suffix) < min(max_item_chars, max_total_chars):
            text_budget, tail_cap, bounded_d, used = max_total_chars - len(suffix), max_item_chars - len(suffix), [], 0
            for chunk in candidates:
                rem = text_budget - used
                if rem <= 0:
                    break
                if len(chunk) > rem or len(chunk) > max_item_chars:
                    prefix = chunk[: max(1, min(tail_cap, rem))].rstrip() or chunk[: max(1, min(tail_cap, rem))]
                    if len(prefix) <= rem:
                        return [*bounded_d, prefix + suffix]
                    break
                bounded_d.append(chunk)
                used += len(chunk)
            if bounded_d:
                last = bounded_d[-1]
                bounded_d[-1] = (
                    (last.rstrip() if len(last) + len(suffix) <= max_item_chars and used + len(suffix) <= max_total_chars
                     else (last[: max(1, tail_cap)].rstrip() or last[: max(1, tail_cap)])) + suffix
                )
                return bounded_d
            first = candidates[0]
            return [(first[: max(1, min(tail_cap, text_budget))].rstrip() or first[:1]) + suffix]
    bounded, used = [], 0
    for chunk in candidates:
        rem = max_total_chars - used
        if rem <= 0:
            break
        if len(chunk) > rem or len(chunk) > max_item_chars:
            bounded.append(append_bounded_ellipsis(chunk, min(max_item_chars, rem)))
            used += len(bounded[-1])
            break
        bounded.append(chunk)
        used += len(chunk)
    if bounded and not bounded[-1].endswith("..."):
        bounded[-1] = append_bounded_ellipsis(bounded[-1], min(max_item_chars, len(bounded[-1]) + (max_total_chars - used)))
    return bounded


def _pin_turn_evidence(
    fields: dict[str, list[str]], turn_key: str, resolve: Callable[[], Path | None] | None,
) -> str | None:
    if not fields or resolve is None or (root := resolve()) is None:
        return None
    from .decision_capture import capture_context_recovery

    digest = capture_context_recovery(
        {"turn_key": turn_key, "evidence": fields}, runtime_root=root, index_and_select=False,
    ).get("sha256")
    return digest if isinstance(digest, str) and BARE_SHA256_PATTERN.fullmatch(digest) else None


def normalize_turn_evidence_candidate(
    candidate: Mapping[str, object], *, turn_key: str = "",
    runtime_root_resolver: Callable[[], Path | None] | None = None,
) -> dict[str, object]:
    """Canonicalize fresh evidence before kernel validation. Never reinterpret receipts."""
    normalized = dict(candidate)
    kind = normalized.get("result_kind")
    if (kind == "wait" and isinstance(turn_key, str) and TURN_KEY_RE.fullmatch(turn_key)
            and normalized.get("turn_key", turn_key) == turn_key):
        # A separate resumption condition can stand alone. Keep it intact and
        # pin the complete explanation before replacing any optional prose.
        from ...authority import validate_public_safe_text

        summary, action = normalized.get("summary"), normalized.get("next_action")
        if (isinstance(summary, str) and len(summary.strip()) > TEXT_LIMITS["summary"]
                and isinstance(action, str) and 0 < len(action.strip()) <= TEXT_LIMITS["next_action"]):
            try:
                validate_public_safe_text("host_result.summary", summary)
                validate_public_safe_text("host_result.next_action", action)
            except ValueError:
                return normalized
            digest = _pin_turn_evidence({"summary": [summary]}, turn_key, runtime_root_resolver)
            if digest:
                normalized["summary"] = f"sha256:{digest}"
        return normalized
    if not isinstance(kind, str) or (kind not in MATERIAL_KINDS and kind != "validated_completion"):
        return normalized
    prepared_by_field: dict[str, tuple[list[str], list[str]]] = {}
    overflow_fields: dict[str, list[str]] = {}
    for field, (max_items, max_item_chars, max_total_chars) in HOST_RESULT_EVIDENCE_LIMITS.items():
        raw = normalized.get(field)
        # One paragraph carries the same evidence as a one-item list. Validate
        # it in full before splitting so a private tail cannot be hidden.
        prepared = _prepare_public_safe_evidence_chunks(
            [raw] if isinstance(raw, str) else raw, field=field, max_items=max_items, max_item_chars=max_item_chars,
        )
        if prepared is not None:
            prepared_by_field[field] = prepared
            if len(prepared[1]) > max_items or sum(len(c) for c in prepared[1][:max_items]) > max_total_chars:
                overflow_fields[field] = prepared[0]
    recovery_sha256 = _pin_turn_evidence(overflow_fields, turn_key, runtime_root_resolver)
    for field, (_, chunks) in prepared_by_field.items():
        if field in overflow_fields and not recovery_sha256 and isinstance(normalized[field], str):
            continue  # Leave unpinned scalar overflow for strict kernel validation.
        max_items, max_item_chars, max_total_chars = HOST_RESULT_EVIDENCE_LIMITS[field]
        normalized[field] = _bound_evidence_chunks(
            chunks, max_items=max_items, max_item_chars=max_item_chars, max_total_chars=max_total_chars,
            recovery_sha256=recovery_sha256 if field in overflow_fields else None,
        )
    return normalized
