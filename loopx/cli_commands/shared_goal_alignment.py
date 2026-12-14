"""CLI surface for read-only shared goal alignment projection.

``loopx shared-goal-alignment`` (alias: ``loopx goal-alignment``) projects the
Stage 1 read-only ``shared_goal_alignment_v0`` view for one registered Agent
around one shared Goal. It derives basis, frontier, claim/lease, eligible work,
drift, and conflict facts using typed source data only.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from ..control_plane.coordination.local_authority import (
    CanonicalAuthorityRequired,
    LocalCoordinationAuthorityUnavailable,
)
from ..control_plane.effect_runtime import EffectRuntimeRejected, effect_runtime_result
from ..control_plane.goals.goal_frontier import (
    autonomous_replan_is_required,
    select_autonomous_replan_obligation,
)
from ..control_plane.todos.contract import normalize_todo_claimed_by
from ..control_plane.todos.path_resolution import resolve_todo_state_path
from ..paths import registry_project_root, validate_goal_id_path_segment


def call_shared_goal_governance(
    method: str,
    params: dict[str, Any],
    *,
    goal_id: str,
    result_key: str,
) -> Any:
    try:
        result = effect_runtime_result(method, params)
    except EffectRuntimeRejected as exc:
        raise ValueError(str(exc)) from None
    if not isinstance(result, Mapping):
        raise RuntimeError(f"TypeScript {method} returned an invalid payload")
    if result.get("ok") is False:
        reason_code = str(result.get("reason_code") or "")
        if reason_code == "canonical_authority_required":
            raise CanonicalAuthorityRequired(
                goal_id=goal_id, operation="todo_read", payload=dict(result),
            )
        raise LocalCoordinationAuthorityUnavailable(
            str(
                result.get("error")
                or result.get("reason")
                or "canonical Todo authority is unavailable"
            ),
            code=reason_code or "local_authority_todo_list_unavailable",
            payload=dict(result),
        )
    if result_key not in result:
        raise RuntimeError(f"TypeScript {method} omitted {result_key}")
    return result[result_key]


def _require_non_blank(
    value: str | None, flag: str, *, strip_result: bool = True
) -> str | None:
    if value is None:
        return None
    stripped = str(value).strip()
    if not stripped:
        raise ValueError(f"{flag} must not be empty or whitespace-only")
    return stripped if strip_result else str(value)


def _anchor_runtime_root(
    runtime_root: Path, *, registry_path: Path | None, project: Path | None = None
) -> Path:
    if not str(runtime_root).strip():
        raise ValueError("runtime_root must not be empty or whitespace-only")
    expanded = runtime_root.expanduser()
    if expanded.is_absolute():
        return expanded
    if registry_path is not None:
        return registry_project_root(registry_path) / expanded
    if project is not None:
        return project.expanduser().resolve() / expanded
    return expanded


def project_shared_goal_alignment(
    *,
    goal_id: str,
    agent_id: str | None,
    project: Path,
    registry_path: Path | None = None,
    runtime_root: Path | None = None,
    status_item: Mapping[str, Any] | None = None,
    project_asset: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Read-only Stage 1 alignment executed in-process in TypeScript."""
    normalized_goal_id = str(goal_id or "").strip()
    if not normalized_goal_id:
        raise ValueError("goal_id must be a non-empty registered goal id")
    normalized_goal_id = validate_goal_id_path_segment(normalized_goal_id)
    normalized_agent_id = normalize_todo_claimed_by(agent_id)
    if not normalized_agent_id:
        raise ValueError("agent_id must be a public-safe agent id")
    replan_obligation = select_autonomous_replan_obligation(
        dict(status_item) if isinstance(status_item, Mapping) else {},
        dict(project_asset) if isinstance(project_asset, Mapping) else None,
        agent_id=normalized_agent_id,
    )
    payload: dict[str, Any] = {
        "goal_id": normalized_goal_id,
        "agent_id": normalized_agent_id,
        "project": str(project),
        "open_lane_replan_obligation_required": autonomous_replan_is_required(
            replan_obligation
        ),
    }
    if registry_path is not None:
        payload["registry_path"] = str(registry_path)
    if runtime_root is not None:
        payload["runtime_root"] = str(
            _anchor_runtime_root(
                runtime_root, registry_path=registry_path, project=project
            )
        )
    return dict(
        call_shared_goal_governance(
            "goal.shared_goal_alignment.read",
            payload,
            goal_id=normalized_goal_id,
            result_key="projection",
        )
    )

PrintPayload = Callable[
    [dict[str, object], str, Callable[[dict[str, object]], str]],
    None,
]


def render_shared_goal_alignment_markdown(payload: dict[str, object]) -> str:
    lines = [
        "# LoopX Shared Goal Alignment",
        "",
        f"- ok: `{payload.get('ok')}`",
    ]
    if payload.get("goal_id"):
        lines.append(f"- goal_id: `{payload.get('goal_id')}`")
    if payload.get("agent_id"):
        lines.append(f"- agent_id: `{payload.get('agent_id')}`")
    if payload.get("error"):
        lines.append(f"- error: {payload.get('error')}")
        return "\n".join(lines)
    lines.append(f"- read_only: `{payload.get('read_only')}`")
    source_basis = payload.get("source_basis")
    if isinstance(source_basis, dict):
        lines.append("- source_basis:")
        lines.append(f"  - revision_basis: `{source_basis.get('revision_basis')}`")
        lines.append(
            f"  - state_event_basis_sequence: `{source_basis.get('state_event_basis_sequence')}`"
        )
        lines.append(
            f"  - source_basis_digest: `{source_basis.get('source_basis_digest')}`"
        )
        if source_basis.get("state_updated_at"):
            lines.append(f"  - state_updated_at: `{source_basis.get('state_updated_at')}`")
    frontier_basis = payload.get("frontier_basis")
    if isinstance(frontier_basis, dict):
        lines.append("- frontier_basis:")
        lines.append(f"  - basis_source: `{frontier_basis.get('basis_source')}`")
        lines.append(
            f"  - based_on_state_event_sequence: `{frontier_basis.get('based_on_state_event_sequence')}`"
        )
        if frontier_basis.get("last_agent_event_id"):
            lines.append(
                f"  - last_agent_event_id: `{frontier_basis.get('last_agent_event_id')}`"
            )
    counts = payload.get("frontier_counts")
    if isinstance(counts, dict):
        lines.append("- frontier_counts:")
        lines.append(
            f"  - current_agent_claimed_advancement_count: {counts.get('current_agent_claimed_advancement_count', 0)}"
        )
        lines.append(
            f"  - unclaimed_advancement_count: {counts.get('unclaimed_advancement_count', 0)}"
        )
        lines.append(
            f"  - other_agent_claimed_advancement_count: {counts.get('other_agent_claimed_advancement_count', 0)}"
        )
    drift = payload.get("drift_facts")
    if isinstance(drift, list) and drift:
        lines.append("- drift_facts:")
        for fact in drift:
            lines.append(f"  - `{fact}`")
    conflict = payload.get("conflict_facts")
    if isinstance(conflict, list) and conflict:
        lines.append("- conflict_facts:")
        for fact in conflict:
            lines.append(f"  - `{fact}`")
    unclaimed = payload.get("unclaimed_eligible_work")
    if isinstance(unclaimed, list) and unclaimed:
        lines.append("- unclaimed_eligible_work:")
        for item in unclaimed:
            if isinstance(item, dict):
                lines.append(
                    f"  - `{item.get('todo_id')}` "
                    f"claim_required=`{item.get('claim_required_before_work')}`"
                )
    peer_frontiers = payload.get("peer_frontiers")
    if isinstance(peer_frontiers, list) and peer_frontiers:
        lines.append("- peer_frontiers:")
        for peer in peer_frontiers:
            if isinstance(peer, dict):
                lines.append(
                    f"  - `{peer.get('agent_id')}` `{peer.get('todo_id')}` "
                    f"priority=`{peer.get('priority')}` domain=`{peer.get('task_domain')}` "
                    f"target=`{peer.get('target_key')}` validation_required=`{peer.get('completion_validation_required')}` "
                    f"lease_active=`{peer.get('lease_active')}`"
                )
    opportunities = payload.get("collaboration_opportunities")
    if isinstance(opportunities, list) and opportunities:
        lines.append("- collaboration_opportunities:")
        for opp in opportunities:
            if isinstance(opp, dict):
                lines.append(
                    f"  - `{opp.get('opportunity_id')}` `{opp.get('kind')}` "
                    f"peer=`{opp.get('peer_agent_id')}`:`{opp.get('peer_todo_id')}` "
                    f"caller_todo=`{opp.get('caller_todo_id')}` "
                    f"advisory_action=`{opp.get('advisory_action')}` "
                    f"grants_authority=`{opp.get('grants_authority')}`"
                )
    return "\n".join(lines)


def register_shared_goal_alignment_command(
    subparsers: argparse._SubParsersAction,
    add_subcommand_format: Callable[[argparse.ArgumentParser], None],
) -> None:
    parser = subparsers.add_parser(
        "shared-goal-alignment",
        aliases=["goal-alignment"],
        help=(
            "Project read-only shared goal alignment facts (basis, frontier, "
            "unclaimed work, drift, conflicts) for one registered Agent."
        ),
    )
    add_subcommand_format(parser)
    parser.add_argument(
        "--goal-id",
        required=True,
        help="Registered Goal id whose alignment is being projected.",
    )
    parser.add_argument(
        "--agent-id",
        required=True,
        help="Registered Agent id for whom the read-only alignment view is computed.",
    )
    parser.add_argument(
        "--project",
        help="Project directory containing the goal or active state. Defaults to the registry goal repository.",
    )


def handle_shared_goal_alignment_command(
    args: argparse.Namespace,
    *,
    registry_path: Path,
    runtime_root_arg: str | None,
    output_format: Callable[..., str],
    print_payload: PrintPayload,
) -> int | None:
    if args.command not in {"shared-goal-alignment", "goal-alignment"}:
        return None
    try:
        goal_id = _require_non_blank(getattr(args, "goal_id", None), "--goal-id")
        if goal_id is None:
            raise ValueError("--goal-id is required")
        goal_id = validate_goal_id_path_segment(goal_id)
        agent_id = _require_non_blank(getattr(args, "agent_id", None), "--agent-id")
        if agent_id is None:
            raise ValueError("--agent-id is required")
        project_arg = _require_non_blank(
            getattr(args, "project", None), "--project", strip_result=False
        )
        validated_runtime_root = _require_non_blank(
            runtime_root_arg, "--runtime-root", strip_result=False
        )
        project_path: Path | None = None
        if project_arg is not None:
            project_path = Path(project_arg).expanduser()
        else:
            resolved_project, _ = resolve_todo_state_path(
                registry_path=registry_path,
                goal_id=goal_id,
                require_existing=False,
            )
            if resolved_project is None:
                raise ValueError(
                    "goal project is not configured in the registry; pass --project"
                )
            project_path = resolved_project

        runtime_root = (
            _anchor_runtime_root(
                Path(validated_runtime_root), registry_path=registry_path
            )
            if validated_runtime_root is not None
            else None
        )
        projection = project_shared_goal_alignment(
            goal_id=goal_id,
            agent_id=agent_id,
            project=project_path,
            registry_path=registry_path,
            runtime_root=runtime_root,
        )
        payload = {"ok": True, **projection}
        exit_code = 0
    except CanonicalAuthorityRequired as exc:
        payload = {**exc.payload, "ok": False, "error_code": exc.code,
            "agent_id": getattr(args, "agent_id", None), "error": str(exc)}
        exit_code = 1
    except Exception as exc:
        payload = {
            "ok": False,
            "goal_id": getattr(args, "goal_id", None),
            "agent_id": getattr(args, "agent_id", None),
            "error": str(exc),
        }
        exit_code = 1

    print_payload(payload, output_format(args), render_shared_goal_alignment_markdown)
    return exit_code
