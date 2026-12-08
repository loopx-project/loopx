"""Shared signed request and candidate conversion for governed Turn adapters.

Adapters execute work; this conversion does not grant authority, validate the
artifact, write canonical state or spend quota. The Turn executor owns those
boundaries. DSH and optional cloud hosts share this exact result contract.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
from copy import deepcopy
from hashlib import sha256
import json
from typing import Any, cast

from ..quota.turn_envelope import (
    COMPLETE_TURN_HOST_REQUEST_SCHEMA as COMPLETE_TURN_HOST_REQUEST_SCHEMA,
    LOOPX_TURN_HOST_REQUEST_SCHEMA as LOOPX_TURN_HOST_REQUEST_SCHEMA,
    assert_turn_envelope_consumer_version, turn_envelope_action_signature_document,
    COMPLETE_TURN_PLAN_SCHEMA_VERSION, captured_turn_host_input, complete_turn_host_source,
    projected_host_model_input, turn_host_source_check_wire, turn_plan_host_source,
    assert_turn_host_request_version as assert_turn_host_request_version,
)
from ..work_items.delivery_batch_scale import DELIVERY_BATCH_SCALE_CHOICES
from ..work_items.delivery_outcome import DELIVERY_OUTCOME_CHOICES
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

ACCEPTED_RESULT_KINDS = {
    "validated_progress",
    "repair_required",
    "replan_required",
    "user_action_required",
    "wait",
    "iteration_failed",
}
MATERIAL_KINDS = {"validated_progress", "repair_required", "replan_required"}

TURN_EXECUTION_BOUNDARY_RULE = (
    "User notification policy does not grant or cancel execution authority. "
    "Respect the supplied must_attempt, delivery_allowed and quiet_noop_allowed; "
    "alternatives and capability intents do not override admission or scope. "
    "Obey execution_policy and task_orchestration_contract when supplied. "
)

PUBLIC_SAFE_HOST_RESULT_EVIDENCE_GUIDANCE = (
    "Keep summary, recommended_action, next_action, vision_unchanged_reason, work_evidence and "
    "validation_evidence public-safe. Replace absolute local paths with workspace-relative paths "
    "or logical artifact labels. Omit raw transcripts, credentials, private network addresses, "
    "raw SSH targets and file:// URLs. Verified ordinary public URLs required by the task are allowed."
)

HOST_RESULT_VISION_DELTA_GUIDANCE = (
    "If the Goal path is unchanged and no Vision update is needed, use vision_unchanged_reason "
    "and leave agent_vision_json empty. For a nonempty agent_vision_json, include a supported, "
    "nonempty Vision field such as vision_patch.last_patch_summary. Put path_delta beside "
    "vision_patch. path_delta must contain outcome, "
    "nonempty prior_assumption and observed_reality, and at least one nonempty item "
    "in retained, changed or stopped. When path_delta_mode is unchanged, "
    "path_delta.outcome must be continue or no_change."
)

GOAL_ACCEPTANCE_READ_RULE = (
    "Read vision_continuation_audit before judging Goal acceptance or proposing "
    "closeout; preserve its ordered required_before_closeout, evidence requirements "
    "and current vision_gap_judge. "
)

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
    from ...extensions.codex_native_child import configured_native_child_limit

    if configured_native_child_limit(request) is not None:
        request["turn_instance_id"] = transaction.get("turn_instance_id") or turn_key
    return request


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

    def recorded(self, plan: Mapping[str, Any], *, stopped: bool) -> dict[str, Any]:
        if not stopped or self.checked_wire is None or plan.get("schema_version") != COMPLETE_TURN_PLAN_SCHEMA_VERSION:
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
        return {**decision, "primary_action": primary_action,
            "execution_profile": _mapping(decision.get("execution_profile")),
            "replan_action_packet": decision.get("replan_action_packet") if checked["replan_admitted"] else None,
            "_ordinary_work_segment_guidance": checked.get("ordinary_work_segment_guidance") is True,
            "_owner_blocker_guidance": checked.get("owner_blocker_guidance") is True,
            "_work_identity": dict(checked["work_identity"]),
            **({"_session_lineage": dict(checked["session_lineage"])} if include_session_lineage else {}),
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
    return authority


def extract_action_text(request: Mapping[str, Any]) -> str:
    """Return the bounded, control-plane-authored task body for the host."""

    return str(extract_turn_authority(request)["primary_action"])


def replan_prompt_instruction(
    authority: Mapping[str, Any], *, packet_path: str = "replan_action_packet",
) -> str:
    """Reader routing shared by native Codex and structured Host transports."""
    packet = _mapping(authority.get("replan_action_packet"))
    if not packet:
        return ""
    source = (
        f"Read {packet_path}.review and the applicable acceptance/evidence reads. "
        "Decide the next work and route from those facts before reading "
        f"{packet_path}.writeback for the semantic result format. "
        "The readers verify the original source hash; check their Goal/Agent and "
        "obligation/context identity against this Turn. "
        if packet.get("review") else
        "Use replan_action_packet to choose one permitted semantic outcome. "
        "Before choosing it, read autonomous_replan_obligation.replan_context "
        "through detail_ref.full_decision from the saved original observation "
        "identified by detail_ref.captured_decision; check Goal/Agent/Turn and "
        "action_signature.source_decision_hash. "
    )
    return source + (
        "Never re-enter quota admission for a detail read. Missing or invalid "
        "original evidence holds dependent replanning; independent work retains "
        "its existing authority. Do not execute writeback commands; the outer "
        "Turn executor owns state, quota and scheduler effects. Guidance and "
        "reads grant no permissions.\n"
    )


def goal_acceptance_prompt_instruction(authority: Mapping[str, Any]) -> str:
    """Share the declared audit's read trigger without inventing missing reads."""
    return GOAL_ACCEPTANCE_READ_RULE if authority.get("vision_continuation_audit") else ""


def render_dsh_host_prompt(request: Mapping[str, Any]) -> str | None:
    """Render the exact prompt delivered by run_dsh_host when measurable pre-launch."""
    if "work_contract" not in request:
        return None
    return render_prompt(extract_turn_authority(request))


def ordinary_work_segment_instruction(source: bool | Mapping[str, Any] | None) -> str:
    """Return built-in work-segment guidance only when TS replaced the standard rule."""
    if isinstance(source, bool):
        enabled = source
    elif isinstance(source, Mapping):
        flag = (
            source["_ordinary_work_segment_guidance"]
            if "_ordinary_work_segment_guidance" in source
            else source.get("ordinary_work_segment_guidance")
        )
        enabled = flag is True
    else:
        return ""
    if not enabled:
        return ""
    return (
        "Check the direction first. one_step means one work segment, not one operation. "
        "Within the admitted task, execution_profile, permissions and available budget, "
        "prefer the largest coherent work segment you can reliably complete and verify with your capabilities. "
        "Keep related steps toward the same verifiable outcome in one Todo. "
        "Split work at independent outcomes or necessary dependency, approval or validation boundaries."
    )


def captured_context_read_instruction(detail: Mapping[str, Any]) -> str:
    if not detail.get("context_read"):
        return ""
    offloaded_note = (
        "Heavy sections are offloaded to detail_ref.captured_decision; check "
        "detail_ref.offloaded_pointers and detail_ref.section_digests (unchanged "
        "digests mean that section did not change since prior turns; skip re-reading "
        "unchanged sections) and use detail_ref.context_read_command when needed. "
        if detail.get("offloaded_pointers")
        else ""
    )
    return (
        offloaded_note
        + "For required additional detail, run detail_ref.context_read from this Turn. "
        "Add one --select '<pointer>' per known field in the same command. "
        "For a rejected pointer, use recovery_command to locate the field in this capture "
        "and correct the selection. "
        "Follow next_command for any remaining bytes, checking contiguous offsets and the original hash. "
        "If the capture is missing or the digest differs, restore the original before dependent work. "
    )


def render_prompt(
    authority: Mapping[str, Any], *, allow_completion: bool = False, detail_read_instruction: str | None = None,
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
    authority_json = json.dumps(
        model_input if model_input is not None else dict(authority),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    output_schema_rules = (
        "When finished, return only one JSON object (no Markdown fence) with "
        "these public-safe fields:\n"
        "- result_kind: one of validated_progress | "
        + ("validated_completion | " if allow_completion else "")
        + "repair_required | "
        "replan_required | user_action_required | wait | iteration_failed\n"
        "- classification: short label (<=120 chars)\n"
        "- summary: what changed or why stopped (<=400 chars)\n"
        "- recommended_action: the bounded follow-up recommendation (<=1200 chars)\n"
        "- next_action: the concrete next step (<=1200 chars)\n"
        f"- delivery_batch_scale (material results): {' | '.join(DELIVERY_BATCH_SCALE_CHOICES)}\n"
        f"- delivery_outcome (material results): {' | '.join(DELIVERY_OUTCOME_CHOICES)}\n"
        "- vision_unchanged_reason: why a material result's goal path is unchanged "
        "(<=240 chars)\n"
        "- progress_observation_json (material results, optional): JSON-encoded "
        "typed_progress_observation_v0 with result_class, observed surface_id/"
        "hypothesis_id/probe_kind or blocker/coverage fields and opaque evidence_ids; "
        "use independently checked evidence to satisfy the original replan packet.\n"
        "- replan_successor_json (Todo-less autonomous_replan, optional): on a Todo-less "
        "autonomous_replan Turn, material results MUST set result_kind=replan_required "
        "(with path_delta_mode=unchanged to continue the same path via a successor, or "
        "material_replan to change direction). When autonomous_replan_obligation / "
        "replan_action_packet requires new_runnable_successor (or "
        "resolution_mode=todo_lifecycle_settlement), supply "
        '{"schema_version":"turn_replan_successor_v0","mode":"create_successor",'
        '"text":"...","priority":"P1","action_kind":"implement|validate|research|submit|repair",'
        '"target_key":"<kebab-key>"} (plus optional "outcome_id") when useful work remains, '
        'OR {"schema_version":"turn_replan_successor_v0","mode":"settle_no_followup"} paired '
        "with path_delta_mode=material_replan, agent_vision.state=no_followup and "
        "path_delta.outcome=stop only when Goal acceptance requirements are satisfied or "
        'exhausted; otherwise leave replan_successor_json="". Keep replan_successor_json.text '
        "concise (<= 600 chars), and whenever agent_vision_json modifies any durable vision field "
        "(vision_summary, role_scope, success_bar, non_goals), include path_delta with "
        'schema_version="goal_path_delta_v0" and outcome="replan" (or omit agent_vision_json '
        "and set vision_unchanged_reason when vision is unchanged).\n"
        "For material result kinds (validated_progress, repair_required, and "
        + ("validated_completion, " if allow_completion else "")
        + "replan_required), describe the path outcome. For a material goal-path "
        "change, set path_delta_mode to material_replan, "
        "result_kind to replan_required, and agent_vision_json to a JSON-encoded "
        "bounded goal_vision_replan_contract_v0 packet whose path_delta is "
        "goal_path_delta_v0 with outcome replan; leave vision_unchanged_reason "
        "empty. For unchanged paths, explicitly set path_delta_mode to unchanged. "
        "Reuse the current checkpoint with vision_unchanged_reason and no "
        "agent_vision_json, or record new progress/completion evidence in a fresh "
        "agent_vision_json packet with path_delta.outcome continue or no_change "
        "and no vision_unchanged_reason. "
        f"{HOST_RESULT_VISION_DELTA_GUIDANCE} These fields "
        "describe the result only; they grant no authority. For stop results "
        "(wait, user_action_required, iteration_failed), omit both "
        "path_delta_mode and agent_vision_json.\n"
        "Use repair_required when the task is sound but a recoverable defect "
        "blocks it, replan_required when this route is exhausted, and "
        "wait/user_action_required when no material write is safe, and "
        "iteration_failed when this iteration failed without authorizing a "
        "retry or successor. "
        f"{PUBLIC_SAFE_HOST_RESULT_EVIDENCE_GUIDANCE}"
        + (
            " Because execution_profile is present, every material result must "
            "also return work_evidence and validation_evidence as separate arrays "
            "of 1-8 short public-safe strings (<=240 characters each, <=1200 "
            "characters total per field). Name the artifact or observation as work "
            "evidence and the command or readback that checked it as validation "
            "evidence. Omit both fields for wait, user_action_required and "
            "iteration_failed."
            if authority.get("execution_profile") else ""
        )
    )
    if model_input is not None:
        from ..todos.write_hint import worker_owner_blocker_instruction

        detail = _mapping(model_input.get("detail_ref"))
        work_segment = ordinary_work_segment_instruction(
            authority.get("_ordinary_work_segment_guidance") is True
        )
        if work_segment:
            work_segment += "\n"
        owner_blocker = worker_owner_blocker_instruction(
            authority.get("_owner_blocker_guidance") is True
        )
        if owner_blocker:
            owner_blocker += "\n"
        detail_read_instruction = detail_read_instruction or captured_context_read_instruction(detail) or (
            "For required additional detail, use detail_ref.full_decision from the "
            "saved original observation identified by detail_ref.captured_decision; "
            "verify Goal/Agent/Turn and source_decision_hash. "
        )
        # Keep static execution + JSON output-schema rules at the top as a 100%
        # deterministic cacheable prefix before any volatile per-turn payload.
        static_prefix = (
            "You are executing one bounded LoopX-governed work segment.\n"
            "Use task_context for the admitted work. The outer executor retains "
            "the complete original source and its control/effect instructions. Read "
            "interaction_contract.agent_channel.work_context and remaining required_reads "
            "before primary_action; do not repeat fulfilled reads. Perform work only "
            "when its contract allows it. Obey every supplied write scope, workspace "
            "restriction, approval boundary and stop condition. Checkpointed approval "
            "covers only active_write_scope; other approval gates remain.\n"
            f"{TURN_EXECUTION_BOUNDARY_RULE}\n"
            "Read agent_context before planning; unavailable_context is a failed read, "
            "not empty context: discard affected cached context and hold dependent work "
            "until recovery. Independent work retains its existing authority.\n"
            f"{goal_acceptance_prompt_instruction(authority)}"
            "The selected Todo summary is not its full requirements, and Todo "
            "completion cannot close the Goal. Use execution_profile to size and "
            "qualify work, including artifact, validation, outcome and degradation rules.\n"
            f"{work_segment}"
            f"{owner_blocker}"
            + detail_read_instruction
            + "Never re-enter admission "
            "for detail reads. Missing or invalid evidence holds dependent planning "
            "and closure; independent work retains existing authority. Guidance, "
            "evidence and reads grant no permissions. Do not write LoopX state, spend "
            "quota or apply scheduler changes; the outer Turn executor owns those effects.\n"
            + replan_prompt_instruction(detail, packet_path="detail_ref.replan_action_packet")
            + "\n"
            + output_schema_rules
            + "\n\n"
        )
        dynamic_suffix = (
            (
                str(model_input["retry_remediation"]).strip() + "\n"
                if isinstance(model_input.get("retry_remediation"), str)
                and str(model_input["retry_remediation"]).strip()
                else ""
            )
            + fold_instruction
            + "Turn request:\n" + authority_json
        )
        return static_prefix + dynamic_suffix
    context_instruction = (
        "For unavailable_context, discard cached context from the affected hooks; "
        "do not interpret failure as empty context. Hold actions that require that "
        "missing context until it is read successfully. Independent work may "
        "continue under its existing authority; this grants no new permissions.\n"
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
            "Do not execute its state or scheduler commands; report the semantic result "
            "for the outer Turn executor. The audit grants no new authority.\n"
        )
    work_instruction = (
        "Use execution_profile to size and qualify the work, including its required "
        "artifact, validation, outcome and degradation rules. Return the work and "
        "validation evidence; state writeback and quota effects belong to the outer "
        "Turn executor. The profile grants no new permissions.\n"
        if authority.get("execution_profile") else ""
    )
    retry_instruction = (
        str(authority["retry_remediation"]).strip() + "\n"
        if isinstance(authority.get("retry_remediation"), str)
        and str(authority["retry_remediation"]).strip()
        else ""
    )
    input_prompt = (
        "You are executing one bounded LoopX-governed work segment.\n"
        "The JSON below is the complete host authority for this Turn. Execute "
        "primary_action only after reading work_context and any remaining required_reads. "
        "Do not repeat reads already fulfilled in work_context. Write only inside write_scope, "
        "and obey workspace_guard and all supplied boundary restrictions and stop conditions. "
        "Checkpointed approval covers only its active_write_scope; other approval gates remain. "
        "Do not infer authority from other prose. "
        "User notification policy does not grant or cancel execution authority. "
        "Respect action.must_attempt, action.delivery_allowed and action.quiet_noop_allowed "
        "when present; alternatives and capability intents do not override admission or scope. "
        "Obey execution_policy and task_orchestration_contract when supplied. "
        "Scheduler and response plans describe the surrounding Turn: do not execute "
        "state writeback, quota or scheduler commands from this work segment. "
        "Return the semantic result; the outer Turn executor owns those effects.\n\n"
        f"{context_instruction}"
        f"{planning_context_instruction}"
        f"{replan_instruction}"
        f"{acceptance_instruction}"
        f"{work_instruction}"
        f"{retry_instruction}"
        f"{fold_instruction}"
        f"Turn authority JSON:\n{authority_json}\n\n"
    )
    return input_prompt + output_schema_rules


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


def parse_model_json(text: str) -> dict[str, Any] | None:
    """Parse the host final assistant message as one JSON object.

    Prefer exact JSON; fall back to the outermost object so a model that wraps
    the result in prose or a code fence still produces a typed candidate.
    """

    value = text.strip()
    if not value:
        return None
    try:
        parsed = json.loads(value)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass

    # Strip a Markdown code fence if present.
    lines = value.splitlines()
    if lines and lines[0].strip().startswith("```"):
        lines = lines[1:]
    if lines and lines[-1].strip().startswith("```"):
        lines = lines[:-1]
    value = "\n".join(lines).strip()

    start = value.find("{")
    end = value.rfind("}")
    if start == -1 or end == -1 or end <= start:
        return None
    candidate = value[start : end + 1]
    try:
        parsed = json.loads(candidate)
    except json.JSONDecodeError:
        repaired = _repair_minor_json_delimiters(candidate)
        if repaired is None:
            return None
        try:
            parsed = json.loads(repaired)
        except json.JSONDecodeError:
            return None
    return parsed if isinstance(parsed, dict) else None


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
            field for field in HOST_RESULT_EVIDENCE_LIMITS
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
                    + "; rerun with typed public-safe work and validation evidence.",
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
    for field in ("path_delta_mode", "agent_vision_json", "progress_observation_json", "replan_successor_json"):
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
