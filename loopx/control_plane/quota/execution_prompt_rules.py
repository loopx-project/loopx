"""Canonical LoopX execution, context-read, and typed-result prompt rules.

Owned inside ``loopx.control_plane.quota`` alongside ``turn_envelope`` and
``context_delivery`` so ``turn_driver`` hosts (``host_candidate``, ``codex_cli``)
and ``heartbeat`` share one source of truth for execution semantics without
duplicating prose across adapters.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ..goals.goal_vision import (
    GOAL_PATH_DELTA_LIST_LIMITS,
    GOAL_PATH_DELTA_SCALAR_LIMITS,
    GOAL_VISION_FIELD_LIMITS,
    GOAL_VISION_TOTAL_LIMIT,
)
from ..work_items.delivery_batch_scale import DELIVERY_BATCH_SCALE_CHOICES
from ..work_items.delivery_outcome import (
    DELIVERY_OUTCOME_CHOICES,
    MATERIAL_DELIVERY_OUTCOMES,
)
from ..work_items.progress_result import (
    PROGRESS_OBSERVATION_SCHEMA_VERSION,
    ProgressResultClass,
)

# ---------------------------------------------------------------------------
# 1. Execution, Scope & Safety Rules (shared by quota, turn_driver & heartbeat)
# ---------------------------------------------------------------------------

SHARED_PUBLIC_SAFE_EVIDENCE_SHORT_RULE = (
    "Protect credentials/private material; publish public-safe evidence."
)

SHARED_GATE_INDEPENDENT_WORK_RULE = (
    "Gate only the affected path; continue independent allowed work."
)

TURN_EXECUTION_BOUNDARY_RULE = (
    "User notification policy does not grant or cancel execution authority. "
    "Respect the supplied must_attempt, delivery_allowed and quiet_noop_allowed; "
    "alternatives and capability intents do not override admission or scope. "
    "Obey execution_policy and task_orchestration_contract when supplied. "
)

CHECKPOINTED_WRITE_APPROVAL_RULE = (
    "The boundary's checkpointed_boundary_authority records existing write approval "
    "only within its active_write_scope. It satisfies the write approval requirement "
    "for those scopes; other scopes, publish, and production actions retain their gates."
)

PUBLIC_SAFE_HOST_RESULT_EVIDENCE_GUIDANCE = (
    "Keep summary, recommended_action, next_action, vision_unchanged_reason, work_evidence and "
    "validation_evidence public-safe. Replace absolute local paths with workspace-relative paths "
    "or logical artifact labels. Omit raw transcripts, credentials, private network addresses, "
    "raw SSH targets and file:// URLs. Verified ordinary public URLs required by the task are allowed."
)

ORDINARY_WORK_SEGMENT_RULE = (
    "Check the direction first. one_step means one work segment, not one operation. "
    "Within the admitted task, execution_profile, permissions and available budget, "
    "prefer the largest coherent work segment you can reliably complete and verify with your capabilities. "
    "Keep related steps toward the same verifiable outcome in one Todo. "
    "Split work at independent outcomes or necessary dependency, approval or validation boundaries."
)

WORK_CONTEXT_UNAVAILABLE_RULE = (
    "Read agent_context before planning; unavailable_context is a failed read, "
    "not empty context: discard affected cached context and hold dependent work "
    "until recovery. Independent work retains its existing authority."
)


WORKFLOW_SKILLS_ROUTING_RULE = (
    "Use LoopX workflow skills available in your current session. "
    "Consult `loopx-project` for Goal lifecycle, registry, or material Goal/acceptance changes, "
    "`loopx-self-repair` for runtime/projection drift, and other packaged LoopX workflow skills "
    "(`loopx-doc-registry`, `loopx-pr-review`, `loopx-pr-program`, `loopx-benchmark`, "
    "`loopx-performance-diagnosis`) when relevant to the admitted work."
)


def outer_executor_effect_boundary_rule(owner: str = "the outer Turn executor") -> str:
    """Align managed Turn LoopX CLI autonomy with `loopx quota` while reconciling outer settlement."""
    return (
        "Within authorized Goal scope, when the LoopX CLI is available, you may run "
        "LoopX CLI state commands directly (such as todo add/update/claim/complete, "
        "lark-inbox, or project refresh-state), aligned with loopx quota mode. "
        f"Avoid duplicating quota spend or scheduler ack/fail commands when {owner} "
        "also reconciles Turn settlement after you return."
    )


OUTER_EXECUTOR_EFFECT_BOUNDARY_RULE = outer_executor_effect_boundary_rule()


def ordinary_work_segment_instruction(source: bool | Mapping[str, Any] | None) -> str:
    """Return built-in work-segment guidance only when TS replaced the standard rule.

    Paired directly with ``quota/turn_envelope.ts:usesStandardOneStepWorkSegment``.
    """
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
    return ORDINARY_WORK_SEGMENT_RULE if enabled else ""


# ---------------------------------------------------------------------------
# 2. `quota context-read` & Detail Read Rules
# ---------------------------------------------------------------------------


def _mapping(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}


def captured_context_read_instruction(detail: Mapping[str, Any]) -> str:
    """Return progressive/delta context-read instructions for a verified capture."""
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


def detail_read_boundary_instruction(
    detail: Mapping[str, Any],
    *,
    override_instruction: str | None = None,
    inline_provenance_note: bool = False,
    effect_owner: str | None = None,
) -> str:
    """Shared detail-read and capture-integrity boundary for v1 complete Turn hosts."""
    if inline_provenance_note:
        detail_read = override_instruction or captured_context_read_instruction(detail) or (
            "Use detail_ref.full_decision only for original context missing after compaction. "
        )
        return (
            "Read the supplied task_context before dependent work. "
            "The host has validated the complete original observation and derived this task view. "
            "detail_ref.captured_decision preserves its Goal/Agent/Turn and source hash provenance; "
            "it is not a prerequisite filesystem read when that observation is present here. "
            "The private capture may be unreadable from sandboxed tools. "
            + detail_read
            + "Never rerun admission to recover the original context. "
            "Other required reads remain mandatory. "
            "Missing or invalid original evidence still holds dependent work and closure; "
            "inline delivery grants no new permissions."
        )
    detail_read = override_instruction or captured_context_read_instruction(detail) or (
        "For required additional detail, use detail_ref.full_decision from the "
        "saved original observation identified by detail_ref.captured_decision; "
        "verify Goal/Agent/Turn and source_decision_hash. "
    )
    effect_rule = (
        outer_executor_effect_boundary_rule(effect_owner)
        if effect_owner is not None
        else OUTER_EXECUTOR_EFFECT_BOUNDARY_RULE
    )
    return (
        detail_read
        + "Never re-enter admission for detail reads. Missing or invalid evidence "
        "holds dependent planning and closure; independent work retains existing "
        "authority. Guidance, evidence and reads grant no permissions. "
        + effect_rule
    )


# ---------------------------------------------------------------------------
# 3. Goal Acceptance, Vision `path_delta`, Replan & Material Evidence Rules
# ---------------------------------------------------------------------------

GOAL_ACCEPTANCE_READ_RULE = (
    "Read vision_continuation_audit before judging Goal acceptance or proposing "
    "closeout; preserve its ordered required_before_closeout, evidence requirements "
    "and current vision_gap_judge. "
)


def goal_acceptance_prompt_instruction(authority: Mapping[str, Any]) -> str:
    """Share the declared audit's read trigger without inventing missing reads."""
    return GOAL_ACCEPTANCE_READ_RULE if authority.get("vision_continuation_audit") else ""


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
        if packet.get("review")
        else "Use replan_action_packet to choose one permitted semantic outcome. "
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


_PROGRESS_RESULT_CLASS_CHOICES = " | ".join(
    choice.value for choice in ProgressResultClass
)

HOST_RESULT_VISION_DELTA_GUIDANCE = (
    "If the Goal path is unchanged and no Vision update is needed, use vision_unchanged_reason "
    "and leave agent_vision_json empty. For a nonempty agent_vision_json, include a supported, "
    "nonempty Vision field such as vision_patch.last_patch_summary. Put path_delta beside "
    "vision_patch. path_delta must contain outcome, "
    "nonempty prior_assumption and observed_reality, and at least one nonempty item "
    "in retained, changed or stopped. When path_delta_mode is unchanged, "
    "path_delta.outcome must be continue or no_change. "
    f"Count vision text in UTF-16 code units (total <={GOAL_VISION_TOTAL_LIMIT}; "
    f"vision_patch.last_patch_summary/replan_trigger_summary/dreaming_policy <={GOAL_VISION_FIELD_LIMITS['last_patch_summary']}, "
    f"role_scope <={GOAL_VISION_FIELD_LIMITS['role_scope']}, "
    f"vision_summary/acceptance_summary <={GOAL_VISION_FIELD_LIMITS['vision_summary']}; "
    f"path_delta.prior_assumption/observed_reality <={GOAL_PATH_DELTA_SCALAR_LIMITS['prior_assumption']}, "
    f"reentry_condition <={GOAL_PATH_DELTA_SCALAR_LIMITS['reentry_condition']}; "
    f"retained/changed/stopped <={GOAL_PATH_DELTA_LIST_LIMITS['retained'][0]} items of <={GOAL_PATH_DELTA_LIST_LIMITS['retained'][1]} units, "
    f"unresolved_questions <={GOAL_PATH_DELTA_LIST_LIMITS['unresolved_questions'][0]}x<={GOAL_PATH_DELTA_LIST_LIMITS['unresolved_questions'][1]}, "
    f"evidence_refs <={GOAL_PATH_DELTA_LIST_LIMITS['evidence_refs'][0]}x<={GOAL_PATH_DELTA_LIST_LIMITS['evidence_refs'][1]})."
)

MATERIAL_PATH_DELTA_MODE_RULE = (
    "For those material results, set path_delta_mode=material_replan and "
    "result_kind=replan_required only when this Turn changes a prior assumption, "
    "route, scope, acceptance rule, or stops prior work; then provide a complete "
    "bounded agent vision packet with goal_path_delta_v0 in agent_vision_json and "
    "leave vision_unchanged_reason empty."
)

UNCHANGED_PATH_DELTA_MODE_RULE = (
    "For routine continuation, retry, successor creation, or no-change replanning, "
    "explicitly set path_delta_mode=unchanged. Reuse the current checkpoint with "
    "vision_unchanged_reason and empty agent_vision_json, or record new "
    "progress/completion evidence in a fresh agent_vision_json packet with "
    "path_delta.outcome continue or no_change and empty vision_unchanged_reason."
)

AUTONOMOUS_REPLAN_SUCCESSOR_RULE = (
    "On a Todo-less autonomous_replan Turn, material results MUST set "
    "result_kind=replan_required (which may use path_delta_mode=unchanged when "
    "continuing the same Goal path via a successor, or path_delta_mode=material_replan "
    "when changing direction). When autonomous_replan_obligation or "
    "replan_action_packet requires new_runnable_successor (or "
    "resolution_mode=todo_lifecycle_settlement), supply replan_successor_json as JSON "
    '{"schema_version":"turn_replan_successor_v0","mode":"create_successor",'
    '"text":"...","priority":"P1","action_kind":"implement|validate|research|submit|repair",'
    '"target_key":"<kebab-key>"} (with optional "outcome_id" to link an uncovered Goal '
    'outcome) when useful in-scope work remains, OR '
    '{"schema_version":"turn_replan_successor_v0","mode":"settle_no_followup"} paired '
    'with path_delta_mode=material_replan, agent_vision.state="no_followup", and '
    'path_delta.outcome="stop" only when all Goal acceptance requirements are satisfied '
    'or exhausted; otherwise leave replan_successor_json="". Keep '
    "replan_successor_json.text concise (<= 600 chars). Reuse the checkpoint via "
    "vision_unchanged_reason when sufficient. A fresh agent_vision_json replaces "
    "the packet. For continue/no_change preserve durable vision_patch fields, "
    "including acceptance_summary. Editing or dropping one requires "
    "path_delta_mode=material_replan with goal_path_delta_v0 outcome=replan."
)

PROGRESS_OBSERVATION_RULE = (
    f"Encode {PROGRESS_OBSERVATION_SCHEMA_VERSION} in progress_observation_json for "
    "delivery_outcome=outcome_gap or a required replan_action_packet semantic delta. "
    "Else leave empty. Gaps need result_class=blocked, work_item_id matching the Todo or "
    "replan obligation, blocker_id and 1-12 independently checked evidence_ids. No completion. "
    f"Other deltas use result_class ({_PROGRESS_RESULT_CLASS_CHOICES}) and observed "
    "surface_id/hypothesis_id/probe_kind or blocker_id/coverage_scope_id. "
    "IDs match [A-Za-z0-9][A-Za-z0-9._:/-]{0,127}. Summaries do not qualify."
)

EXECUTION_PROFILE_EVIDENCE_RULE = (
    "For those material results, preserve the actual delivery_batch_scale and "
    "delivery_outcome selected from the signed execution_profile's work and outcome "
    "requirements. Return work_evidence and validation_evidence as separate non-empty "
    "arrays of short public-safe strings; name the artifact or observed work in the "
    "first and the independent command or readback in the second. For legacy requests "
    "without execution_profile, use null when evidence is not supplied. For stop "
    "results, set both evidence fields to null."
)

STRUCTURED_EXECUTION_PROFILE_EVIDENCE_RULE = (
    " Because execution_profile is present, every material result must "
    "also return work_evidence and validation_evidence as separate arrays "
    "of 1-8 short public-safe strings (<=240 characters each, <=1200 "
    "characters total per field). Name the artifact or observation as work "
    "evidence and the command or readback that checked it as validation "
    "evidence. Omit both fields for wait, user_action_required and "
    "iteration_failed."
)


SELECTED_TODO_RESULT_RULE = (
    "Use validated_completion when all selected Todo requirements are met. "
    "For verified partial work use validated_progress and name the remaining check or iteration in next_action."
)


def build_codex_material_result_instructions(
    checked: Mapping[str, Any] | None = None,
) -> tuple[str, ...]:
    """Use Core's dispatch decision. Historical envelopes lack this check."""
    return (
        f"Return only the schema-constrained result. {SELECTED_TODO_RESULT_RULE} "
        "For completion the adapter validates and durably closes the Todo before writeback. "
        "Neither result proves Goal closure. For validated_progress, validated_completion, "
        "repair_required, or replan_required, fill every material field with public-safe evidence.",
        EXECUTION_PROFILE_EVIDENCE_RULE,
        PUBLIC_SAFE_HOST_RESULT_EVIDENCE_GUIDANCE,
        MATERIAL_PATH_DELTA_MODE_RULE,
        UNCHANGED_PATH_DELTA_MODE_RULE,
        AUTONOMOUS_REPLAN_SUCCESSOR_RULE if checked is None or checked["replan_admitted"]
        else 'Leave replan_successor_json="" on ordinary work Turns.',
        PROGRESS_OBSERVATION_RULE,
    )


_SETTLEABLE_DELIVERY_OUTCOME_CHOICES: tuple[str, ...] = tuple(
    choice
    for choice in DELIVERY_OUTCOME_CHOICES
    if choice in {item.value for item in MATERIAL_DELIVERY_OUTCOMES}
)


def build_structured_result_schema_rules(
    *, allow_completion: bool, has_execution_profile: bool, include_replan_rules: bool = True,
) -> str:
    """Assemble structured-host JSON output-schema rules from shared canonical rules."""
    replan_field = (
        f"- replan_successor_json (Todo-less autonomous_replan, optional): {AUTONOMOUS_REPLAN_SUCCESSOR_RULE}\n"
        if include_replan_rules
        else "- replan_successor_json (optional): omit or empty on ordinary work Turns.\n"
    )
    return (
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
        f"- delivery_outcome (material results): {' | '.join(_SETTLEABLE_DELIVERY_OUTCOME_CHOICES)} (surface_only cannot settle)\n"
        "- vision_unchanged_reason: why a material result's goal path is unchanged "
        "(<=240 chars)\n"
        f"- progress_observation_json (material results): {PROGRESS_OBSERVATION_RULE}\n"
        + replan_field
        + (SELECTED_TODO_RESULT_RULE + "\n" if allow_completion else "")
        + "For material result kinds (validated_progress, repair_required, and "
        + ("validated_completion, " if allow_completion else "")
        + "replan_required), describe the path outcome. "
        f"{MATERIAL_PATH_DELTA_MODE_RULE} {UNCHANGED_PATH_DELTA_MODE_RULE} "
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
        + (STRUCTURED_EXECUTION_PROFILE_EVIDENCE_RULE if has_execution_profile else "")
    )
