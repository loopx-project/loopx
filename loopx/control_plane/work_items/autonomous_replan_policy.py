"""Python adapter for TS-owned autonomous replan policy, identity, and CLI actions."""

from __future__ import annotations

import shlex
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import cast

from ..effect_runtime import EffectRuntimeRejected, effect_runtime_result
from ..todos.contract import normalize_todo_id, normalize_todo_replan_obligation_id
from .replan_settlement import (
    project_todo_lifecycle_settlement_reentry as project_todo_lifecycle_reentry_effect,
)

Payload = dict[str, object]
PayloadView = Mapping[str, object]
PublicSafeText = Callable[..., str | None]

MAX_AUTONOMOUS_REPLAN_TRIGGERS = 3
AUTONOMOUS_REPLAN_STALL_THRESHOLD = 2
AUTONOMOUS_REPLAN_DEFAULT_STOP_CONTRACT_ID = "autonomous_replan_default_v0"
AUTONOMOUS_REPLAN_DEFAULT_STOP_CONDITION = (
    "stop only the affected path when required access, destructive git, production actions, "
    "or owner-only decisions exceed existing user authority. Keep authorized private reads "
    "within their storage and publication boundaries; do not expose credentials or disclose "
    "private material beyond that authority. Continue independent authorized replan work "
    "while honoring explicit stops"
)
AUTONOMOUS_REPLAN_DIGEST_COMPATIBILITY_STOP_CONDITION = (
    "stop this replan path until a compatible reader validates its digest-bound "
    "review guard"
)
REPLAN_NOVELTY_POLICY_SCHEMA_VERSION = "replan_evidence_delivery_policy_v0"
TODO_LIFECYCLE_SETTLEMENT_RESOLUTION_MODE = "todo_lifecycle_settlement"
REPLAN_NOVELTY_GUIDANCE = (
    " Use the host-projected coverage ledger and produce a typed semantic delta; "
    "repeated observations cannot close replan."
)
MONITOR_NO_CHANGE_STREAK_THRESHOLD = 5

_POLICY_HANDLER = "work_item.autonomous_replan_policy.evaluate"


@dataclass(slots=True)
class TriggerEvidenceSummary:
    """Single-pass summary across replan trigger evidence."""

    dead_monitor: PayloadView | None = None
    blocked_successor: PayloadView | None = None
    review: PayloadView | None = None
    typed_progress: PayloadView | None = None
    has_agent_attribution: bool = False
    has_stall_loop: bool = False
    has_periodic_review: bool = False
    agent_ids: set[str] = field(default_factory=set)


def _to_plain_json(value: object) -> object:
    if isinstance(value, Mapping):
        return {str(k): _to_plain_json(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_to_plain_json(item) for item in value]
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def _evaluate_ts_policy(request: Payload) -> Payload:
    try:
        result = effect_runtime_result(_POLICY_HANDLER, request)
    except EffectRuntimeRejected as exc:
        raise ValueError(str(exc)) from None
    if not isinstance(result, Mapping):
        raise RuntimeError("TypeScript autonomous_replan_policy result must be an object")
    return dict(result)


def _optional_payload(value: object) -> Payload | None:
    return dict(value) if isinstance(value, Mapping) else None


def _summary_to_payload(summary: TriggerEvidenceSummary) -> Payload:
    return {
        "dead_monitor": _optional_payload(summary.dead_monitor),
        "blocked_successor": _optional_payload(summary.blocked_successor),
        "review": _optional_payload(summary.review),
        "typed_progress": _optional_payload(summary.typed_progress),
        "has_agent_attribution": summary.has_agent_attribution,
        "has_stall_loop": summary.has_stall_loop,
        "has_periodic_review": summary.has_periodic_review,
        "agent_ids": sorted(summary.agent_ids),
    }


def summarize_trigger_evidence(evidence: Sequence[PayloadView]) -> TriggerEvidenceSummary:
    """Collect trigger categories, agent attribution, and review state in one pass."""

    result = _evaluate_ts_policy(
        {
            "operation": "summarize_trigger_evidence",
            "evidence": [_to_plain_json(item) for item in evidence],
        }
    )
    raw_agents = result.get("agent_ids")
    agents = (
        {str(agent) for agent in raw_agents if str(agent).strip()}
        if isinstance(raw_agents, list)
        else set()
    )
    return TriggerEvidenceSummary(
        dead_monitor=_optional_payload(result.get("dead_monitor")),
        blocked_successor=_optional_payload(result.get("blocked_successor")),
        review=_optional_payload(result.get("review")),
        typed_progress=_optional_payload(result.get("typed_progress")),
        has_agent_attribution=bool(result.get("has_agent_attribution")),
        has_stall_loop=bool(result.get("has_stall_loop")),
        has_periodic_review=bool(result.get("has_periodic_review")),
        agent_ids=agents,
    )


def todo_actions_for_summary(
    summary: TriggerEvidenceSummary,
    *,
    first_open: PayloadView,
    public_safe_compact_text: PublicSafeText,
) -> list[Payload]:
    """Build capped todo action guidance from summarized trigger evidence."""

    first_open_text = public_safe_compact_text(first_open.get("text"), limit=140)
    raw_priority = first_open.get("priority")
    result = _evaluate_ts_policy(
        {
            "operation": "todo_actions_for_summary",
            "summary": _summary_to_payload(summary),
            "first_open_text": first_open_text,
            "first_open_priority": _to_plain_json(raw_priority) if raw_priority else None,
        }
    )
    raw_actions = result.get("todo_actions")
    return (
        [dict(item) for item in raw_actions if isinstance(item, Mapping)]
        if isinstance(raw_actions, list)
        else []
    )


def recommended_action_for_summary(summary: TriggerEvidenceSummary) -> str:
    """Resolve the primary recommended action from summarized trigger evidence."""

    result = _evaluate_ts_policy(
        {
            "operation": "recommended_action_for_summary",
            "summary": _summary_to_payload(summary),
        }
    )
    return str(result.get("recommended_action") or "")


def extra_fields_for_summary(summary: TriggerEvidenceSummary) -> Payload:
    """Build optional frontier and review baseline fields from summarized triggers."""

    result = _evaluate_ts_policy(
        {
            "operation": "extra_fields_for_summary",
            "summary": _summary_to_payload(summary),
        }
    )
    raw_extra = result.get("extra_fields")
    return dict(raw_extra) if isinstance(raw_extra, Mapping) else {}


def build_replan_novelty_policy() -> dict[str, str]:
    """Bind replan evidence delivery to the host-projected ledger."""

    return {
        "schema_version": REPLAN_NOVELTY_POLICY_SCHEMA_VERSION,
        "evidence_source": "compact_run_history",
        "delivery": "host_projected",
        "writeback": "typed_semantic_delta",
    }


def with_replan_novelty_guidance(action: str) -> str:
    """Make the policy visible once on every replan primary action."""

    marker = "host-projected coverage ledger"
    normalized = str(action or "").strip()
    return normalized if marker in normalized else normalized + REPLAN_NOVELTY_GUIDANCE


def replan_obligation_id_from_packet(value: object) -> str | None:
    packet: PayloadView = value if isinstance(value, Mapping) else {}
    return normalize_todo_replan_obligation_id(packet.get("obligation_id"))


def todo_lifecycle_settlement_obligation(value: PayloadView) -> PayloadView | None:
    """Return the lifecycle-settlement subtype from a status payload or obligation."""

    raw_obligation = value.get("autonomous_replan_obligation")
    obligation: PayloadView = raw_obligation if isinstance(raw_obligation, Mapping) else value
    if obligation.get("resolution_mode") != TODO_LIFECYCLE_SETTLEMENT_RESOLUTION_MODE:
        return None
    return obligation


def project_todo_lifecycle_settlement_reentry(
    payload: PayloadView,
    *,
    goal_id: str,
    lifecycle_actor_args: str,
    scoped_cli_args: str,
    runtime_root: str | None = None,
    quota_guard_action: str | None = None,
) -> Payload | None:
    """Adapt a lifecycle obligation to the TS-owned reentry projection."""

    obligation = todo_lifecycle_settlement_obligation(payload)
    if obligation is None:
        return None
    raw_triggers = obligation.get("triggers")
    triggers: list[Payload] = [
        {
            key: item.get(key)
            for key in ("kind", "todo_id", "completion_turn_key")
            if item.get(key) is not None
        }
        for item in (raw_triggers if isinstance(raw_triggers, list) else [])
        if isinstance(item, Mapping)
        and item.get("kind") == "completed_advancement_without_successor"
        and normalize_todo_id(item.get("todo_id"))
    ]
    return dict(
        project_todo_lifecycle_reentry_effect(
            goal_id=goal_id,
            runtime_root=runtime_root,
            triggers=triggers,
            lifecycle_actor_args=shlex.split(lifecycle_actor_args),
            quota_scoped_args=shlex.split(scoped_cli_args),
            quota_guard_argv=shlex.split(quota_guard_action) if quota_guard_action else None,
        )
    )


def build_autonomous_replan_cli_actions(
    payload: PayloadView,
    *,
    goal_id: str,
    settlement_args: str,
    scoped_cli_args: str,
    quota_spend_action: str,
    settlement_chain_ready: bool,
    command_prefix: str = "loopx",
    lifecycle_actor_args: str = "",
    runtime_root: str | None = None,
    successor_closeout_guard: str | None = None,
    quota_guard_action: str | None = None,
) -> list[str]:
    """Build exact next CLI actions from TS-owned replan policy rules."""

    result = _evaluate_ts_policy(
        {
            "operation": "build_cli_actions",
            "payload": _to_plain_json(payload),
            "goal_id": goal_id,
            "settlement_args": settlement_args,
            "scoped_cli_args": scoped_cli_args,
            "quota_spend_action": quota_spend_action,
            "settlement_chain_ready": settlement_chain_ready,
            "command_prefix": command_prefix,
            "lifecycle_actor_args": shlex.split(lifecycle_actor_args),
            "quota_scoped_argv": shlex.split(scoped_cli_args),
            "runtime_root": runtime_root,
            "successor_closeout_guard": successor_closeout_guard,
            "quota_guard_argv": (
                shlex.split(quota_guard_action) if quota_guard_action else None
            ),
        }
    )
    raw_actions = result.get("next_cli_actions")
    return (
        [str(action) for action in cast(list[object], raw_actions)]
        if isinstance(raw_actions, list)
        else []
    )


def ensure_replan_novelty_policy(obligation: PayloadView) -> Payload:
    """Upgrade any legacy obligation onto the policy-owned evidence path."""

    result = _evaluate_ts_policy(
        {
            "operation": "ensure_novelty_policy",
            "obligation": _to_plain_json(obligation),
        }
    )
    normalized = result.get("obligation")
    if not isinstance(normalized, Mapping):
        raise RuntimeError("TypeScript ensure_novelty_policy result must be an object")
    return dict(normalized)
