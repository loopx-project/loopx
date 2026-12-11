"""Bounded, read-only Goal acceptance observations; never completion authority."""

from __future__ import annotations

from typing import Any

from .acceptance_readback import configured_checks

from ..todos.user_gate import open_user_gate_todo_items
from ..todos.contract import normalize_todo_decision_scope
from ..runtime.public_safety import public_safe_compact_text, validate_public_safe_value
from .goal_vision_read_model import acceptance_gaps_from_agent_vision
from .goal_frontier.semantic_history import latest_agent_vision_from_status_payload
from .goal_frontier.outcome_continuity import (
    acceptance_gaps_from_outcome_checkpoint,
    latest_outcome_vision_checkpoint_from_status_payload,
)

GOAL_ACCEPTANCE_OBSERVATION_SCHEMA_VERSION = "goal_acceptance_observation_projection_v0"
OBSERVATION_LIMIT = 12
# These are historical observations, not acceptance milestones or permissions.
OBSERVED_LIFECYCLE_FLAGS = frozenset(
    {
        "connected",
        "mapped",
        "refreshed",
        "adapter_inspected",
        "run_recorded",
        "reward_judged",
        "operator_approved",
        "controller_ready",
    }
)


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _rows(value: Any) -> list[dict[str, Any]]:
    return (
        [row for row in value if isinstance(row, dict)]
        if isinstance(value, list)
        else []
    )


def _strings(value: Any) -> list[str]:
    return (
        [item for item in value if isinstance(item, str)]
        if isinstance(value, list)
        else []
    )


def _text(value: Any) -> str | None:
    # Validate before truncation so a long safe prefix cannot conceal a secret.
    if not isinstance(value, str):
        return None
    try:
        validate_public_safe_value(value)
    except ValueError:
        return None
    return public_safe_compact_text(value, limit=420)


def _resolve_attached_contract(item: dict[str, Any], asset: dict[str, Any]) -> dict[str, Any] | None:
    keys = {"outcome_requirements", "goal_objective", "acceptance_tree"}
    for candidate in (
        item.get("goal_acceptance_contract"), asset.get("goal_acceptance_contract"),
        _dict(item.get("agent_todos")).get("goal_acceptance_contract"),
        _dict(asset.get("agent_todos")).get("goal_acceptance_contract"),
    ):
        if isinstance(candidate, dict) and (configured_checks(candidate) is not None or any(candidate.get(k) for k in keys)):
            return candidate
    return None


_INFEASIBLE_BUDGET_STATUSES = frozenset(
    {"deadline_infeasible", "token_infeasible", "eval_slot_infeasible"}
)
_VIABLE_ROUTE_DISPOSITIONS = frozenset(
    {"probe_then_decide", "viable_direct_continuation", "upside_tail_only"}
)


def _resolve_metric_budget_action(
    budget_feasibility: dict[str, Any], fallback_action: str | None = None
) -> str:
    rec = _text(budget_feasibility.get("recommended_action"))
    if rec in {
        "branch_counterfactual_architecture_from_best_checkpoint",
        "probe_counterfactual_mechanism_before_switching",
        "retain_verified_checkpoint_budget_exhausted",
    }:
        return rec
    status = _text(budget_feasibility.get("status"))
    sw_disp = _text(budget_feasibility.get("switch_mechanism_disposition"))
    probe_disp = _text(budget_feasibility.get("bounded_probe_disposition"))
    if sw_disp == "probe_then_decide":
        return "probe_counterfactual_mechanism_before_switching"
    if sw_disp in {"reject_infeasible", "dominated_by_baseline"} or (
        status in _INFEASIBLE_BUDGET_STATUSES
    ):
        if (
            probe_disp in _VIABLE_ROUTE_DISPOSITIONS
            or budget_feasibility.get("reversible_probe_feasible") is True
        ):
            return "probe_counterfactual_mechanism_before_switching"
        return "retain_verified_checkpoint_budget_exhausted"
    if fallback_action in {
        "probe_counterfactual_mechanism_before_switching",
        "retain_verified_checkpoint_budget_exhausted",
    }:
        return fallback_action
    return "branch_counterfactual_architecture_from_best_checkpoint"


def _select_stalled_metric_and_action(
    guidance: dict[str, Any], stalled_rows: list[dict[str, Any]]
) -> tuple[dict[str, Any], str]:
    top_rec = _text(guidance.get("recommended_action"))
    if not stalled_rows:
        return {}, _resolve_metric_budget_action({}, top_rec)
    action_rank = {
        "branch_counterfactual_architecture_from_best_checkpoint": 0,
        "probe_counterfactual_mechanism_before_switching": 1,
        "retain_verified_checkpoint_budget_exhausted": 2,
    }
    status_rank = {
        "feasible": 0,
        "feasible_with_unknown_bounds": 1,
        "unknown_budget_bounds": 2,
    }
    scored: list[tuple[tuple[int, int, int, str], dict[str, Any], str]] = []
    for idx, row in enumerate(stalled_rows):
        bf = _dict(row.get("budget_feasibility"))
        act = _resolve_metric_budget_action(
            bf, top_rec if len(stalled_rows) == 1 else None
        )
        st = _text(bf.get("status")) or ""
        pst = _text(bf.get("bounded_probe_status")) or ""
        feas_r = status_rank.get(
            st,
            3 if pst == "feasible" else 4 if pst == "feasible_with_unknown_bounds" else 5,
        )
        key = (
            action_rank.get(act, 2),
            0 if row.get("primary") is True else 1,
            feas_r,
            _text(row.get("id")) or f"~{idx:04d}",
        )
        scored.append((key, row, act))
    scored.sort(key=lambda item: item[0])
    best_action = scored[0][2]
    selected_id = _text(guidance.get("selected_metric_id"))
    if selected_id:
        for _key, row, act in scored:
            if _text(row.get("id")) == selected_id and act == best_action:
                return row, act
    return scored[0][1], best_action


def _append_tree_guidance_observations(
    acceptance_contract: dict[str, Any] | None,
    gaps: list[dict[str, Any]],
    guards: list[dict[str, Any]],
) -> None:
    guidance = _dict(_dict(_dict(acceptance_contract).get("acceptance_tree")).get("turn_guidance"))
    g_kind = guidance.get("kind")
    if g_kind == "blocked_m1_prerequisite":
        fg_ids = ", ".join(str(g.get("id")) for g in _rows(guidance.get("failing_gates")) if g.get("id"))
        gaps.append({
            "kind": "acceptance_tree_m1_gate_failed", "owner": None, "observed_at": None,
            "source": "acceptance_tree", "reason_code": "prerequisite_gate_failed",
            "reason": _text(f"Prerequisite GateNode failed ({fg_ids or 'unverified'}); metric ratchet promotion is voided"),
            "evidence_required": "Repair failing prerequisite GateNodes and rerun `loopx goal-acceptance run-tree`",
        })
    elif g_kind == "noise_limited_micro_gains":
        nm = _rows(guidance.get("noise_limited_metrics"))
        probe_ref = _text((nm[0] if nm else {}).get("probe_candidate_ref")) or "candidate"
        gaps.append({
            "kind": "acceptance_tree_noise_limited_gain", "owner": None, "observed_at": None,
            "source": "acceptance_tree", "reason_code": "paired_abba_repeat_verification_recommended",
            "reason": _text(f"Micro-gain on {probe_ref} fell within empirical noise floor; L4 branching held"),
            "resolution_hint": _text("Re-verify candidate with paired_abba (--baseline-cwd) or repeat measurements before advancing ratchet"),
            "evidence_required": None,
        })
    elif g_kind == "stalled_l4_branching":
        sm = _rows(guidance.get("stalled_metrics"))
        selected_sm, l4_action = _select_stalled_metric_and_action(guidance, sm)
        best_ref = _text(selected_sm.get("best_candidate_ref")) or "best_checkpoint"
        plateau_reason = _text(selected_sm.get("plateau_reason"))
        dead_ends = [d for d in (_text(x) for x in _strings(selected_sm.get("dead_end_exclusions"))) if d]
        bf = _dict(selected_sm.get("budget_feasibility"))
        bf_status = _text(bf.get("status"))
        reason_text = (
            "Marginal Token-ROI collapsed below self-calibrated step floor"
            if plateau_reason == "token_roi_collapsed"
            else "Metric trajectory reached a noise-cleared self-calibrated plateau"
        )
        if l4_action == "retain_verified_checkpoint_budget_exhausted":
            reason_code = "l4_branching_budget_infeasible"
            hint_parts = [
                f"Retain verified checkpoint {best_ref} and stop unconfirmable mechanism branching"
            ]
            if bf_status and bf_status != "unknown_budget_bounds":
                hint_parts.append(f"budget feasibility: {bf_status}")
            work_window = bf.get("remaining_work_window_minutes")
            if isinstance(work_window, (int, float)) and not isinstance(work_window, bool):
                hint_parts.append(f"remaining work window: {work_window:g}m")
            if dead_ends:
                hint_parts.append(f"recorded dead-ends ({', '.join(dead_ends[:4])})")
        elif l4_action == "probe_counterfactual_mechanism_before_switching":
            reason_code = "l4_bounded_probe_recommended"
            if bf_status in _INFEASIBLE_BUDGET_STATUSES:
                hint_parts = [
                    f"Full mechanism switch exceeds remaining budget ({bf_status}); run a bounded diagnostic probe from verified checkpoint {best_ref}"
                ]
            else:
                hint_parts = [
                    f"Run a reversible diagnostic probe from verified checkpoint {best_ref} before committing to a counterfactual mechanism switch"
                ]
            if dead_ends:
                hint_parts.append(f"exclude dead-end candidates ({', '.join(dead_ends[:4])})")
            if (
                bf_status
                and bf_status != "unknown_budget_bounds"
                and bf_status not in _INFEASIBLE_BUDGET_STATUSES
            ):
                hint_parts.append(f"budget feasibility: {bf_status}")
        else:
            reason_code = "l4_counterfactual_branching_recommended"
            hint_parts = [f"Branch a counterfactual architecture family from verified checkpoint {best_ref}"]
            if dead_ends:
                hint_parts.append(f"exclude dead-end candidates ({', '.join(dead_ends[:4])})")
            if bf_status and bf_status != "unknown_budget_bounds":
                hint_parts.append(f"budget feasibility: {bf_status}")
        gaps.append({
            "kind": "acceptance_tree_l4_stall", "owner": None, "observed_at": None,
            "source": "acceptance_tree", "reason_code": reason_code,
            "reason": _text(reason_text),
            "resolution_hint": _text("; ".join(hint_parts)),
            "evidence_required": None,
        })
    elif g_kind == "awaiting_owner_gate":
        pog = _dict(guidance.get("pending_owner_gate"))
        guards.append({
            "kind": "acceptance_tree_owner_gate", "todo_id": None, "owner": None,
            "blocks_agent": _text(pog.get("requested_by_agent_id")),
            "reason": _text(f"Pending Owner Gate ({pog.get('gate_id') or 'relaxation'}) requires local Owner approval"),
            "evidence_required": "Resolve pending AcceptanceTree Owner Gate via Workbench or `resolve-tree-gate`",
            "decision_scope": "acceptance_tree:owner_gate",
        })


def build_goal_acceptance_observation(
    goal: dict[str, Any], item: dict[str, Any] | None
) -> dict[str, Any]:
    """Reuse acceptance rules over already-read runs, keeping per-agent lineage.

    The collected history and Todo projections are bounded; empty observations
    cannot establish complete Goal acceptance. Retained lane history, when
    present, owns current vision identity. No file, quota, or mutation IO.
    """
    item = _dict(item)
    asset = _dict(item.get("project_asset"))
    runs = _rows(goal.get("latest_runs"))
    goal_id = _text(goal.get("id")) or "unknown"
    runs = [run for run in runs if run.get("goal_id") in (None, goal.get("id"))]
    semantic_contexts = _rows(_dict(goal.get("semantic_history")).get("agents"))
    historical_progress: list[dict[str, Any]] = []
    seen_flags: set[str] = set()
    for source in runs:
        for flag in _strings(source.get("lifecycle_flags")):
            if flag not in OBSERVED_LIFECYCLE_FLAGS or flag in seen_flags:
                continue
            seen_flags.add(flag)
            historical_progress.append(
                {
                    "kind": flag,
                    "observed_at": _text(source.get("generated_at")),
                    "source": "run_history",
                    "evidence_refs": [_text(source.get("run_id"))]
                    if _text(source.get("run_id"))
                    else [],
                }
            )
    for flag in _strings(goal.get("lifecycle_flags")):
        if flag in OBSERVED_LIFECYCLE_FLAGS and flag not in seen_flags:
            seen_flags.add(flag)
            historical_progress.append(
                {
                    "kind": flag,
                    "observed_at": None,
                    "source": "legacy_lifecycle_flags",
                    "evidence_refs": [],
                }
            )

    agents = list(
        dict.fromkeys(
            [
                str(
                    _dict(run.get("agent_vision")).get("agent_id")
                    or run.get("agent_id")
                    or ""
                )
                for run in runs
                if isinstance(run.get("agent_vision"), dict)
            ]
            + [
                str(context.get("agent_id") or "").strip()
                for context in semantic_contexts
                if str(context.get("agent_id") or "").strip()
            ]
        )
    )
    gaps: list[dict[str, Any]] = []
    for agent in agents:
        # Unknown agent identity is kept unknown, never assigned to another lane.
        agent_runs = [
            run
            for run in runs
            if str(
                _dict(run.get("agent_vision")).get("agent_id")
                or run.get("agent_id")
                or ""
            )
            == agent
        ]
        vision = latest_agent_vision_from_status_payload(
            {"run_history": {"goals": [{**goal, "latest_runs": agent_runs}]}},
            goal_id=goal_id, agent_id=agent or None,
        )
        patch = _dict(_dict(vision).get("vision_patch"))
        checkpoint = latest_outcome_vision_checkpoint_from_status_payload(
            {"run_history": {"goals": [goal]}}, goal_id=goal_id, agent_id=agent or None,
        )
        agent_gaps = acceptance_gaps_from_agent_vision(
            vision, goal_status=goal.get("status")
        ) + acceptance_gaps_from_outcome_checkpoint(vision, checkpoint)
        for gap in agent_gaps:
            gaps.append(
                {
                    "kind": _text(gap.get("kind")) or "acceptance_gap",
                    "owner": _text(gap.get("agent_id")),
                    "reason": _text(patch.get("replan_trigger_summary"))
                    if patch.get("replan_trigger_summary")
                    and gap.get("kind") == "vision_acceptance_gap"
                    else _text(gap.get("replan_trigger_summary")),
                    "evidence_required": _text(patch.get("acceptance_summary"))
                    if gap.get("kind") == "vision_acceptance_gap"
                    else _text(gap.get("acceptance_summary")),
                    "observed_at": _text(gap.get("generated_at")),
                    "source": gap.get("source") or "latest_agent_vision",
                    **{
                        key: gap[key]
                        for key in ("reason_code", "component_checks", "resolution_hint")
                        if key in gap
                    },
                }
            )
    guards: list[dict[str, Any]] = []
    user_group = _dict(item.get("user_todos") or asset.get("user_todos"))
    for todo in open_user_gate_todo_items(user_group):
        if todo.get("status", "open") not in {"open", "blocked"}:
            continue
        scope = normalize_todo_decision_scope(todo.get("decision_scope"))
        scope_label = (
            ":".join(str(scope[key]) for key in ("kind", "granularity", "scope_key"))
            if scope
            else None
        )
        guards.append(
            {
                "kind": "user_gate",
                "todo_id": _text(todo.get("todo_id")),
                "owner": None,
                "blocks_agent": _text(todo.get("blocks_agent")),
                "reason": _text(todo.get("title") or todo.get("text")),
                "evidence_required": _text(todo.get("resume_when")),
                "decision_scope": _text(scope_label),
            }
        )
    if item.get("waiting_on") in {"controller", "user_or_controller"} and not guards:
        guards.append(
            {
                "kind": "operator_gate",
                "todo_id": None,
                "blocks_agent": None,
                "owner": _text(asset.get("owner")),
                "reason": _text(item.get("operator_question") or asset.get("gate")),
                "evidence_required": _text(item.get("next_handoff_condition")),
                "decision_scope": None,
            }
        )
    sources_missing = [
        name for cond, name in (
            (not item, "attention_queue"), (not agents, "agent_vision"),
            (bool(item.get("todo_projection_gap") or asset.get("todo_projection_gap")), "todo_projection"),
            (bool(item.get("stale_latest_run_warning")), "current_run"),
        ) if cond
    ]
    acceptance_contract = _resolve_attached_contract(item, asset)
    _append_tree_guidance_observations(acceptance_contract, gaps, guards)
    return {
        "schema_version": GOAL_ACCEPTANCE_OBSERVATION_SCHEMA_VERSION,
        "goal_id": goal_id,
        "read_only": True,
        "acceptance_assessed": False,
        "coverage": "partial" if item or runs or semantic_contexts else "unavailable",
        "missing_sources": sources_missing,
        "truncated": len(gaps) > OBSERVATION_LIMIT or len(guards) > OBSERVATION_LIMIT,
        "historical_progress": historical_progress[:OBSERVATION_LIMIT],
        "acceptance_gaps": gaps[:OBSERVATION_LIMIT],
        "guards": guards[:OBSERVATION_LIMIT],
        "next_action": _text(
            asset.get("next_action") or item.get("recommended_action")
        ),
        "next_action_source": "attention_queue" if item else None,
        # Executed configured checks are narrower than independent Goal
        # acceptance. Keep acceptance_assessed false and preserve their basis.
        **({"goal_acceptance_contract": acceptance_contract} if acceptance_contract is not None else {}),
    }


def attach_goal_acceptance_observations(
    payload: dict[str, Any], *, history: dict[str, Any]
) -> None:
    items = _rows(_dict(payload.get("attention_queue")).get("items"))
    sources = {goal.get("id"): goal for goal in _rows(history.get("goals"))}
    for goal in _rows(_dict(payload.get("run_history")).get("goals")):
        item = next(
            (row for row in items if row.get("goal_id") == goal.get("id")), None
        )
        goal["acceptance_observation"] = build_goal_acceptance_observation(
            {
                **sources.get(goal.get("id"), goal),
                "lifecycle_flags": goal.get("lifecycle_flags"),
            },
            item,
        )
