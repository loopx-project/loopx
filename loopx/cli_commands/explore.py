from __future__ import annotations

import argparse
import json
from functools import partial
from pathlib import Path
from typing import Any, Callable

from ..capabilities.explore.result_log import (
    DEFAULT_FINDING_LIMIT,
    DEFAULT_MERMAID_NODE_LIMIT,
    EDGE_TYPES,
    FINDING_STATUSES,
    NODE_KINDS,
    NODE_STATUSES,
    append_explore_result_event,
    build_explore_edge_event,
    build_explore_finding_event,
    build_explore_graph_view,
    build_explore_node_event,
    build_explore_result_projection,
    explore_result_log_path,
    load_explore_result_events_strict,
)
from ..control_plane.projects.registry_codec import load_registry
from ..control_plane.runtime.runtime_projection_route import (
    compact_goal_source_runtime_route,
    resolve_goal_source_runtime_route,
)
from ..paths import resolve_runtime_root
from .explore_feishu_commands import (
    FEISHU_SINK_EXPLORE_COMMANDS,
    handle_explore_feishu_command,
    register_explore_feishu_commands,
)
from .explore_planning_commands import (
    STATELESS_EXPLORE_PLANNING_COMMANDS,
    handle_stateless_explore_planning_command,
    register_explore_planning_commands,
)
from .explore_turn_context import (
    OutputFormat,
    PrintPayload,
    handle_explore_turn_context,
    register_explore_turn_context,
    render_explore_turn_context_markdown,
)


def register_explore_commands(
    subparsers: argparse._SubParsersAction,
    add_subcommand_format: Callable[[argparse.ArgumentParser], None],
) -> None:
    parser = subparsers.add_parser(
        "explore",
        help="Record the exploration topology and project it into a Feishu/Lark result board.",
    )
    sub = parser.add_subparsers(dest="explore_command", required=True)

    register_explore_turn_context(sub, add_subcommand_format)

    schema = sub.add_parser("schema", help="Print the result-board schema and LoopX mapping.")
    add_subcommand_format(schema)

    node = sub.add_parser(
        "node",
        help="Add or update one exploration node (question, area, hypothesis, experiment, artifact).",
    )
    add_subcommand_format(node)
    node.add_argument("--goal-id", required=True)
    node.add_argument("--title", required=True, help="Compact public-safe node statement.")
    node.add_argument("--node-id", help="Stable node id; reuse it to update the same node.")
    node.add_argument("--kind", dest="node_kind", choices=sorted(NODE_KINDS))
    node.add_argument("--status", choices=sorted(NODE_STATUSES))
    node.add_argument("--summary", help="Optional compact public-safe detail.")
    node.add_argument(
        "--blocked-reason",
        help="Required when --status blocked: why the loop is stuck.",
    )
    node.add_argument("--parent", dest="parent_id", help="Parent node id for the topology tree.")
    _add_common_record_args(node)

    edge = sub.add_parser("edge", help="Link two exploration nodes with a typed edge.")
    add_subcommand_format(edge)
    edge.add_argument("--goal-id", required=True)
    edge.add_argument("--from", dest="from_node", required=True, help="Source node id.")
    edge.add_argument("--to", dest="to_node", required=True, help="Target node id.")
    edge.add_argument("--type", dest="edge_type", required=True, choices=sorted(EDGE_TYPES))
    edge.add_argument("--summary", help="Optional compact edge label detail.")
    edge.add_argument("--confidence", type=float, help="0..1 confidence.")
    edge.add_argument("--agent-id")
    edge.add_argument("--run-id")

    finding = sub.add_parser(
        "finding",
        help="Record one finding, optionally attached to a node; reuse --finding-id to update it.",
    )
    add_subcommand_format(finding)
    finding.add_argument("--goal-id", required=True)
    finding_input = finding.add_mutually_exclusive_group(required=True)
    finding_input.add_argument("--title", help="Compact public-safe finding statement.")
    finding_input.add_argument("--result-json", help="Record a Todo-bound result attachment and return its measurement feedback.")
    finding.add_argument("--todo-id", help="Open claimed Todo for --result-json.")
    finding.add_argument("--turn-instance-id", help="Current Turn identity for --result-json.")
    finding.add_argument("--finding-id", help="Stable finding id; reuse it to update the same finding.")
    finding.add_argument("--node", dest="node_id", help="Node id this finding belongs to.")
    finding.add_argument("--status", choices=sorted(FINDING_STATUSES))
    finding.add_argument("--summary", help="Optional compact public-safe detail.")
    finding.add_argument("--confidence", type=float, help="0..1 confidence.")
    finding.add_argument("--measurements-json", help="JSON file containing one to eight sourced measurements for this node.")
    finding.add_argument("--measurement-context-json", help="Reuse explicit comparison_scope, input_revision and evaluation_ref from this JSON file; --measurements-json then supplies only metric/result fields.")
    _add_common_record_args(finding)

    summary = sub.add_parser(
        "summary",
        help="Build the bounded result projection that display sinks render.",
    )
    add_subcommand_format(summary)
    summary.add_argument("--goal-id", required=True)
    _add_projection_limit_args(summary)
    summary.add_argument("--agent-id", help="Registered agent whose live research lineage is displayed.")

    observe = sub.add_parser("observe", help="Record typed research evidence on an existing Explore node; grants no execution or closure authority.")
    add_subcommand_format(observe)
    observe.add_argument("--goal-id", required=True)
    observe.add_argument("--observation-json", required=True, help="File containing a typed_research_observation_v0 envelope.")
    observe.add_argument("--agent-id")

    observe_external = sub.add_parser(
        "observe-external",
        help="Project explicitly parent-admitted external evidence onto an existing same-goal Explore node; never executes providers automatically.",
    )
    add_subcommand_format(observe_external)
    observe_external.add_argument("--goal-id", required=True)
    observe_external.add_argument("--node", dest="node_id", required=True, help="Existing target node id inside the same Goal.")
    observe_external.add_argument("--plan-json", required=True, metavar="FILE")
    observe_external.add_argument("--receipt-json", required=True, metavar="FILE")
    observe_external.add_argument("--admission-json", required=True, metavar="FILE")
    observe_external.add_argument("--expected-goal-id", help="Optional expected source Goal id; fails closed on mismatch.")
    observe_external.add_argument("--agent-id")
    observe_external.add_argument("--execute", action="store_true", help="Write sanitized findings to the Goal Explore log (dry-run by default).")

    import_citations = sub.add_parser(
        "import-citations",
        help="One-way read-only export of authorized answered citations from a deepresearch ledger into an enabled Goal Explore node.",
    )
    add_subcommand_format(import_citations)
    import_citations.add_argument("--goal-id", required=True)
    import_citations.add_argument("--node", dest="node_id", required=True, help="Existing target node id inside the same Goal.")
    import_citations.add_argument("--project", required=True, help="Project directory holding .loopx/deepresearch/.")
    import_citations.add_argument("--claim-id", dest="claim_ids", action="append", default=[], help="Optional authorized claim id to export; repeatable.")
    import_citations.add_argument("--expected-goal-id", help="Optional expected source Goal id; fails closed on mismatch.")
    import_citations.add_argument("--agent-id")
    import_citations.add_argument("--execute", action="store_true", help="Write sanitized citation refs to the Goal Explore log (dry-run by default).")

    presentation = sub.add_parser(
        "presentation",
        help="Assess readability and derive same-source canonical/executive views.",
    )
    add_subcommand_format(presentation)
    presentation.add_argument("--goal-id", required=True)
    _add_projection_limit_args(presentation)
    presentation.add_argument("--agent-id", help="Registered agent whose live research lineage is displayed.")

    source_reconcile = sub.add_parser(
        "source-history-reconcile",
        help=(
            "Recover registered public-safe results from another runtime log. "
            "Preview only unless --execute; never deletes remote rows."
        ),
    )
    add_subcommand_format(source_reconcile)
    source_reconcile.add_argument("--goal-id", required=True)
    source_reconcile.add_argument(
        "--candidate-runtime-root",
        required=True,
        help="Runtime root containing the candidate goal result log.",
    )
    _add_config_path_arg(source_reconcile)
    source_reconcile.add_argument("--execute", action="store_true")

    graph = sub.add_parser(
        "graph",
        help="Export the exploration topology as Mermaid flowchart source or graph JSON.",
    )
    add_subcommand_format(graph)
    graph.add_argument("--goal-id", required=True)
    _add_projection_limit_args(graph)
    graph.add_argument("--agent-id", help="Registered agent whose live research lineage is displayed.")
    graph.add_argument(
        "--graph-format",
        choices=["mermaid", "json"],
        default="mermaid",
    )
    graph.add_argument(
        "--status",
        dest="graph_statuses",
        action="append",
        choices=sorted(NODE_STATUSES),
        default=[],
        help="Keep nodes with this status. Repeatable; combined with --tag using AND.",
    )
    graph.add_argument(
        "--tag",
        dest="graph_tags",
        action="append",
        default=[],
        help="Keep nodes with any requested exact tag. Repeatable.",
    )
    graph.add_argument(
        "--include-ancestors",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Keep ancestors of matching nodes so the focused topology retains context.",
    )
    graph.add_argument("--out", help="Also write the graph to this local file.")

    register_explore_planning_commands(
        sub,
        add_subcommand_format,
        _add_projection_limit_args,
    )

    register_explore_feishu_commands(
        sub,
        add_subcommand_format,
        _add_config_path_arg,
        _add_projection_limit_args,
    )


def _add_common_record_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--agent-id")
    parser.add_argument("--run-id")
    parser.add_argument(
        "--evidence-ref",
        action="append",
        default=[],
        help="Public relative ref or opaque id, never a local absolute path. Repeatable.",
    )
    parser.add_argument("--tag", action="append", default=[])
    parser.add_argument("--supersedes", help="Result id this event supersedes.")


def _add_config_path_arg(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--config-path",
        help="Local board config path. Defaults beside the LoopX registry.",
    )


def _add_projection_limit_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--finding-limit", type=int, default=DEFAULT_FINDING_LIMIT)
    parser.add_argument("--mermaid-node-limit", type=int, default=DEFAULT_MERMAID_NODE_LIMIT)


def _projection_for(
    args: argparse.Namespace,
    *,
    runtime_root: Path,
    finding_limit_override: int | None = None,
    registry: dict[str, Any] | None = None,
    source_registry: Path | None = None,
) -> dict[str, object]:
    log_path = explore_result_log_path(runtime_root, args.goal_id)
    events = load_explore_result_events_strict(log_path, goal_id=args.goal_id)
    finding_limit = (
        int(args.finding_limit)
        if finding_limit_override is None
        else int(finding_limit_override)
    )
    if finding_limit < 0:
        finding_limit = len(events)
    projection = build_explore_result_projection(
        events,
        goal_id=args.goal_id,
        finding_limit=max(0, finding_limit),
        mermaid_node_limit=max(1, int(args.mermaid_node_limit)),
    )
    projection["log_path"] = str(log_path)
    if source_registry is not None:
        registry = load_registry(source_registry)
    if registry is not None:
        from ..capabilities.explore.research_frontier import attach_research_execution_projection
        attach_research_execution_projection(projection, events=events, registry=registry,
            runtime_root=runtime_root, agent_id=getattr(args, "agent_id", None))
    return projection


def _append_event_payload(event: dict[str, object], *, runtime_root: Path, goal_id: str) -> dict[str, object]:
    payload = append_explore_result_event(explore_result_log_path(runtime_root, goal_id), event)
    payload["goal_id"] = goal_id
    payload["event"] = event
    return payload


def _record_work_finding(args: argparse.Namespace, *, registry_path: Path, runtime_root: Path) -> dict[str, object]:
    from ..capabilities.explore.result_writeback import record_work_finding

    if any(getattr(args, field) not in (None, [])
           for field in ("finding_id", "node_id", "status", "summary", "confidence", "run_id",
                         "measurements_json", "measurement_context_json", "evidence_ref", "tag", "supersedes")):
        raise ValueError("--result-json cannot be combined with unscoped finding fields")
    return record_work_finding(
        json.loads(Path(args.result_json).expanduser().read_text(encoding="utf-8")),
        registry_path=registry_path, runtime_root=runtime_root, goal_id=args.goal_id,
        agent_id=args.agent_id, todo_id=args.todo_id, turn_instance_id=args.turn_instance_id,
    )


def _goal_orchestration_boundary(registry: dict[str, object], *, goal_id: str, runtime_root: Path | None = None) -> dict[str, object] | None:
    """Read the Goal boundary with the same live Explore preference as quota.

    Machine mode enables guidance only; spawn permissions remain Goal-owned.
    Unregistered Goals retain the disabled planner response.
    """

    goals = registry.get("goals")
    if not isinstance(goals, list):
        return None
    for goal in goals:
        if not isinstance(goal, dict) or str(goal.get("id") or "") != goal_id:
            continue
        if runtime_root is not None:
            from ..capabilities.explore.machine_defaults import resolve_explore_goal
            goal = resolve_explore_goal(goal, runtime_root)
        spawn_policy = goal.get("spawn_policy")
        return spawn_policy if isinstance(spawn_policy, dict) else None
    return None


def _tree_lines(tree: object, *, indent: int = 0) -> list[str]:
    lines: list[str] = []
    if not isinstance(tree, list):
        return lines
    for branch in tree:
        if not isinstance(branch, dict):
            continue
        lines.append(f"{'  ' * indent}- [{branch.get('status')}] {branch.get('title')}")
        lines.extend(_tree_lines(branch.get("children"), indent=indent + 1))
    return lines


def render_explore_markdown(payload: dict[str, object]) -> str:
    if not payload.get("ok") or ("graph_enabled" in payload and "harness_enabled" in payload):
        return render_explore_turn_context_markdown(payload)
    from ..capabilities.explore.quantitative_planning import render_quantitative_planning_markdown

    quant_md = render_quantitative_planning_markdown(payload)
    if quant_md is not None:
        return quant_md
    lines = ["# LoopX Explore", ""]
    for key in (
        "schema_version",
        "goal_id",
        "execute",
        "event_kind",
        "result_id",
        "event_id",
        "finding_id",
        "node_id",
        "sink_visibility",
        "message_id",
        "card_file",
        "out",
        "presentation_mode",
        "source_revision",
    ):
        if payload.get(key) not in (None, ""):
            lines.append(f"- {key}: `{payload.get(key)}`")
    feedback = payload.get("measurement_feedback")
    if isinstance(feedback, list):
        for group in feedback:
            measurement = group["latest"]["measurement"]
            previous = group["previous_best"]
            lines.append(
                f"- {group['metric']}: {measurement['value']} {group['unit']} "
                f"(previous best: {previous['value'] if previous else 'unknown'}, "
                f"improvement: {group['improvement']})"
            )
    comparison = payload.get("search_comparison")
    if isinstance(comparison, dict):
        lines.append(f"- {comparison['guidance']}")
    counts = payload.get("counts")
    research = payload.get("research_frontier")
    live_research = payload.get("research_execution_frontier")
    if isinstance(live_research, dict):
        lines.append(f"- research execution ({live_research['agent_id']}): {live_research['pending_count']} pending, "
                     f"{live_research['scheduled_count']} scheduled, {live_research['observed_count']} observed, "
                     f"{live_research['ineligible_count']} ineligible, {live_research['dismissed_count']} dismissed, "
                     f"{live_research['deferred_count']} deferred")
        for gap in live_research["gaps"]:
            lines.append(f"  - {gap['gap_id']}: {gap['status']}")
    if isinstance(research, dict):
        lines.append(f"- research composition (read-only): {research['pending_count']} pending, "
                     f"{research['observed_count']} observed, {research['ineligible_count']} ineligible")
        for gap in research["gaps"]:
            lines.append(f"  - {gap['gap_id']}: {gap['state']} ({gap['reason']})")
        if research["omitted_count"]:
            lines.append(f"  - {research['omitted_count']} additional candidates omitted from this bounded view")
    observation = payload.get("observation")
    if isinstance(observation, dict):
        lines.append(f"- research observation: `{observation['explore_node_id']}`; "
                     f"replayed={payload.get('replayed')}; written={payload.get('written')}")
    if isinstance(counts, dict):
        lines.append(
            f"- map: `{counts.get('node_count')} nodes, {counts.get('edge_count')} edges, "
            f"{counts.get('finding_count')} findings`"
        )
    row_counts = payload.get("row_counts")
    if isinstance(row_counts, dict):
        joined = ", ".join(f"{key}={value}" for key, value in row_counts.items())
        lines.append(f"- rows: `{joined}`")
    reason_codes = payload.get("reason_codes")
    if isinstance(reason_codes, list) and reason_codes:
        lines.append(f"- reason_codes: `{', '.join(str(item) for item in reason_codes)}`")
    if payload.get("strategy"):
        lines.append(f"- strategy: `{payload.get('strategy')}`")
    if payload.get("harness_profile"):
        lines.append(f"- harness_profile: `{payload.get('harness_profile')}`")
    gate = payload.get("orchestration_gate")
    if isinstance(gate, dict) and gate:
        lines.append(
            "- orchestration_gate: "
            f"`state={gate.get('state')} reason={gate.get('reason')} "
            f"spawn_allowed={gate.get('spawn_allowed')} max_children={gate.get('max_children')} "
            f"width={gate.get('effective_width')}/{gate.get('requested_width')}`"
        )
    if payload.get("issue_width") not in (None, ""):
        lines.append(f"- issue_width: `{payload.get('issue_width')}`")
    if payload.get("worker_width") not in (None, ""):
        lines.append(f"- worker_width_ceiling: `{payload.get('worker_width')}`")
    if payload.get("branch_fill_policy") not in (None, ""):
        lines.append(f"- branch_fill_policy: `{payload.get('branch_fill_policy')}`")
    if payload.get("verification_budget") not in (None, ""):
        lines.append(f"- verification_budget: `{payload.get('verification_budget')}`")
    ab_result = payload.get("ab_result")
    if isinstance(ab_result, dict):
        if ab_result.get("baseline_serial_theta") is not None:
            lines.append(
                "- ab_estimate: "
                f"`baseline={ab_result.get('baseline_serial_theta')}, "
                f"dspark={ab_result.get('dspark_selected_theta')}, "
                f"speedup={ab_result.get('estimated_speedup_vs_baseline')}x`"
            )
        else:
            lines.append(
                "- ab_estimate: "
                f"`baseline_evidence={ab_result.get('baseline_expected_evidence_units')}, "
                f"dspark_evidence={ab_result.get('dspark_expected_evidence_units')}, "
                f"speedup={ab_result.get('estimated_speedup_vs_baseline')}x`"
            )
    selected_branches = payload.get("selected_branches")
    if isinstance(selected_branches, list) and selected_branches:
        lines.extend(["", "## Predicted Branches", ""])
        for branch in selected_branches:
            if not isinstance(branch, dict):
                continue
            lines.append(
                f"- {branch.get('branch_role')} `{branch.get('todo_id')}` "
                f"score=`{branch.get('score')}` confidence=`{branch.get('confidence')}`: "
                f"{branch.get('text')}"
            )
            commands = branch.get("suggested_commands")
            if isinstance(commands, list) and commands:
                for command in commands:
                    lines.append(f"  - `{command}`")
    selected_worker_branches = payload.get("selected_worker_branches")
    if isinstance(selected_worker_branches, list) and selected_worker_branches:
        lines.extend(["", "## Worker Branches", ""])
        for branch in selected_worker_branches:
            if not isinstance(branch, dict):
                continue
            todo_ids = ", ".join(str(todo_id) for todo_id in branch.get("todo_ids") or [])
            lines.append(
                f"- {branch.get('branch_role')} `{branch.get('branch_id')}` "
                f"worker=`{branch.get('worker_hint')}` confidence=`{branch.get('confidence')}` "
                f"evidence=`{branch.get('expected_evidence_units')}`"
            )
            if todo_ids:
                lines.append(f"  - todos: `{todo_ids}`")
            commands = branch.get("suggested_commands")
            if isinstance(commands, list) and commands:
                for command in commands[:4]:
                    lines.append(f"  - `{command}`")
    tree_lines = _tree_lines(payload.get("tree"))
    if tree_lines:
        lines.extend(["", "## Topology", "", *tree_lines])
    stuck = payload.get("stuck")
    if isinstance(stuck, list) and stuck:
        lines.extend(["", "## Blocked", ""])
        for item in stuck:
            if isinstance(item, dict):
                reason = str(item.get("blocked_reason") or "").strip()
                lines.append(f"- {item.get('title')}" + (f" - {reason}" if reason else ""))
    findings = payload.get("findings")
    if isinstance(findings, list) and findings:
        lines.extend(["", "## Findings", ""])
        for item in findings:
            if isinstance(item, dict):
                lines.append(f"- [{item.get('status')}] {item.get('finding')}")
    mermaid = payload.get("mermaid")
    if isinstance(mermaid, str) and mermaid and payload.get("graph_format") != "json":
        lines.extend(["", "## Mermaid", "", "```mermaid", mermaid, "```"])
    card_markdown = payload.get("card_markdown")
    if isinstance(card_markdown, str) and card_markdown:
        lines.extend(["", "## Card", "", card_markdown])
    warnings = payload.get("warnings")
    if isinstance(warnings, list) and warnings:
        lines.extend(["", "## Warnings", ""])
        lines.extend(f"- {warning}" for warning in warnings)
    lines.append("")
    return "\n".join(lines)


def handle_explore_command(
    args: argparse.Namespace,
    *,
    registry_path: Path,
    runtime_root_arg: str | None,
    print_payload: PrintPayload,
    output_format: OutputFormat,
) -> int | None:
    if args.command != "explore":
        return None
    if args.explore_command == "turn-context":
        return handle_explore_turn_context(
            args,
            registry_path=registry_path,
            runtime_root_arg=runtime_root_arg,
            print_payload=print_payload,
            output_format=output_format,
        )
    fmt = output_format(args)
    activation: dict[str, object] | None = None
    try:
        if args.explore_command in STATELESS_EXPLORE_PLANNING_COMMANDS:
            payload = handle_stateless_explore_planning_command(args)
            print_payload(payload, fmt, render_explore_markdown)
            return 0 if payload.get("ok") else 1
        registry = load_registry(registry_path)
        runtime_root = resolve_runtime_root(registry, runtime_root_arg)
        if args.explore_command in (
            {"schema", "source-history-reconcile"} | FEISHU_SINK_EXPLORE_COMMANDS
        ):
            from ..extensions.lark import LARK_EXTENSION_ID, LARK_PROJECTION_SINK_PERMISSION
            from ..extensions.runtime import default_extension_state_file, resolve_extension_activation

            activation = resolve_extension_activation(
                LARK_EXTENSION_ID,
                state_file=default_extension_state_file(runtime_root),
                required_permissions=(LARK_PROJECTION_SINK_PERMISSION,),
            )
        source_runtime_route = None
        goal_id = str(getattr(args, "goal_id", "") or "")
        if goal_id:
            source_runtime_route = resolve_goal_source_runtime_route(
                registry_path=registry_path,
                goal_id=goal_id,
                runtime_root_override=runtime_root_arg,
                registry=registry,
            )
            runtime_root = Path(str(source_runtime_route["source_runtime_root"]))
        source_registry = Path(str(source_runtime_route["source_registry"])) if source_runtime_route else registry_path
        same_source = source_registry.resolve() == registry_path.resolve()
        projection_for = partial(_projection_for, registry=registry if same_source else None,
                                 source_registry=None if same_source else source_registry)
        if args.explore_command == "schema":
            from ..extensions.lark.presentation.explore_results import lark_explore_schema_payload

            payload = lark_explore_schema_payload()
        elif args.explore_command == "node":
            event = build_explore_node_event(
                goal_id=args.goal_id,
                title=args.title,
                node_id=args.node_id,
                node_kind=args.node_kind,
                status=args.status,
                summary=args.summary,
                blocked_reason=args.blocked_reason,
                parent_id=args.parent_id,
                agent_id=args.agent_id,
                run_id=args.run_id,
                evidence_refs=args.evidence_ref,
                tags=args.tag,
                supersedes=args.supersedes,
            )
            payload = _append_event_payload(event, runtime_root=runtime_root, goal_id=args.goal_id)
        elif args.explore_command == "edge":
            event = build_explore_edge_event(
                goal_id=args.goal_id,
                from_node=args.from_node,
                to_node=args.to_node,
                edge_type=args.edge_type,
                summary=args.summary,
                confidence=args.confidence,
                agent_id=args.agent_id,
                run_id=args.run_id,
            )
            payload = _append_event_payload(event, runtime_root=runtime_root, goal_id=args.goal_id)
        elif args.explore_command == "finding" and args.result_json:
            payload = _record_work_finding(args, registry_path=source_registry, runtime_root=runtime_root)
        elif args.explore_command == "finding":
            if args.todo_id or args.turn_instance_id:
                raise ValueError("--todo-id and --turn-instance-id require --result-json")
            measurements = (json.loads(Path(args.measurements_json).read_text(encoding="utf-8"))
                            if args.measurements_json else None)
            if args.measurement_context_json:
                if measurements is None:
                    raise ValueError("--measurement-context-json requires --measurements-json")
                from ..capabilities.explore.measurements import normalize_measurements

                measurements = normalize_measurements(measurements, measurement_context=json.loads(
                    Path(args.measurement_context_json).read_text(encoding="utf-8")))
            event = build_explore_finding_event(
                goal_id=args.goal_id,
                title=args.title,
                finding_id=args.finding_id,
                node_id=args.node_id,
                status=args.status,
                summary=args.summary,
                confidence=args.confidence,
                agent_id=args.agent_id,
                run_id=args.run_id,
                evidence_refs=args.evidence_ref,
                tags=args.tag,
                supersedes=args.supersedes,
                measurements=measurements,
            )
            payload = _append_event_payload(event, runtime_root=runtime_root, goal_id=args.goal_id)
        elif args.explore_command == "observe":
            from ..capabilities.explore.research_evidence import append_research_observation

            observation = json.loads(Path(args.observation_json).read_text(encoding="utf-8"))
            if not isinstance(observation, dict):
                raise ValueError("research observation must be an object")
            payload = append_research_observation(
                explore_result_log_path(runtime_root, args.goal_id), goal_id=args.goal_id,
                observation=observation, agent_id=args.agent_id,
                registry_path=source_registry,
                runtime_root=runtime_root,
            )
        elif args.explore_command == "observe-external":
            from ..capabilities.explore.research_bridge import project_external_evidence_to_explore

            plan = json.loads(Path(args.plan_json).expanduser().read_text(encoding="utf-8"))
            receipt_raw = json.loads(Path(args.receipt_json).expanduser().read_text(encoding="utf-8"))
            receipt = receipt_raw.get("receipt", receipt_raw) if isinstance(receipt_raw, dict) else receipt_raw
            admission = json.loads(Path(args.admission_json).expanduser().read_text(encoding="utf-8"))
            if not all(isinstance(item, dict) for item in (plan, receipt, admission)):
                raise ValueError("plan, receipt, and admission must be JSON objects")
            payload = project_external_evidence_to_explore(
                registry_path=source_registry,
                runtime_root=runtime_root,
                goal_id=args.goal_id,
                node_id=args.node_id,
                plan=plan,
                receipt=receipt,
                admission=admission,
                agent_id=args.agent_id,
                expected_goal_id=args.expected_goal_id,
                execute=bool(args.execute),
            )
        elif args.explore_command == "import-citations":
            from ..capabilities.explore.research_bridge import export_deepresearch_citations_to_explore

            payload = export_deepresearch_citations_to_explore(
                project=Path(args.project).expanduser(),
                registry_path=source_registry,
                runtime_root=runtime_root,
                goal_id=args.goal_id,
                node_id=args.node_id,
                agent_id=args.agent_id,
                expected_goal_id=args.expected_goal_id,
                claim_ids=args.claim_ids or None,
                execute=bool(args.execute),
            )
        elif args.explore_command == "summary":
            payload = projection_for(args, runtime_root=runtime_root)
        elif args.explore_command == "presentation":
            from ..presentation.explore_views import build_explore_presentation_bundle

            projection = projection_for(
                args,
                runtime_root=runtime_root,
                finding_limit_override=-1,
            )
            payload = build_explore_presentation_bundle(projection)
        elif args.explore_command == "source-history-reconcile":
            from ..capabilities.explore.source_history_reconcile import reconcile_explore_source_history
            from ..extensions.lark.presentation.explore_results import read_lark_explore_local_config
            from ..extensions.lark.presentation.explore_singleflight import default_lark_explore_config_path

            config_path = (
                Path(args.config_path).expanduser()
                if getattr(args, "config_path", None)
                else default_lark_explore_config_path(source_registry)
            )
            local = read_lark_explore_local_config(config_path)
            result_records = (
                local.get("result_records")
                if isinstance(local.get("result_records"), dict)
                else {}
            )
            payload = reconcile_explore_source_history(
                canonical_log_path=explore_result_log_path(runtime_root, args.goal_id),
                candidate_log_path=explore_result_log_path(
                    Path(args.candidate_runtime_root), args.goal_id
                ),
                goal_id=args.goal_id,
                registered_result_keys=set(result_records),
                execute=bool(args.execute),
            )
        elif args.explore_command == "graph":
            projection = projection_for(args, runtime_root=runtime_root)
            graph_view = build_explore_graph_view(
                projection.get("nodes") or [],
                projection.get("edges") or [],
                statuses=args.graph_statuses,
                tags=args.graph_tags,
                include_ancestors=bool(args.include_ancestors),
                node_limit=max(1, int(args.mermaid_node_limit)),
            )
            payload = {
                "ok": True,
                "schema_version": "loopx_explore_graph_v0",
                "goal_id": args.goal_id,
                "graph_format": args.graph_format,
                "counts": projection.get("counts"),
                "graph_counts": graph_view.get("graph_counts"),
                "filter": graph_view.get("filter"),
                "nodes": graph_view.get("nodes"),
                "edges": graph_view.get("edges"),
                "mermaid": graph_view.get("mermaid"),
            }
            if args.out:
                out_path = Path(args.out).expanduser()
                out_path.parent.mkdir(parents=True, exist_ok=True)
                if args.graph_format == "mermaid":
                    out_path.write_text(str(graph_view.get("mermaid") or "") + "\n", encoding="utf-8")
                else:
                    graph_json = {
                        "goal_id": args.goal_id,
                        "graph_counts": graph_view.get("graph_counts"),
                        "filter": graph_view.get("filter"),
                        "nodes": graph_view.get("nodes"),
                        "edges": graph_view.get("edges"),
                    }
                    out_path.write_text(
                        json.dumps(graph_json, ensure_ascii=False, indent=2) + "\n",
                        encoding="utf-8",
                    )
                payload["out"] = str(out_path)
        elif args.explore_command == "todo-branch-plan":
            from ..capabilities.explore.harness_gate import GATE_STATE_DISABLED
            from ..capabilities.explore.resource_portfolio import parse_resource_counts
            from ..capabilities.explore.todo_branch_plan import (
                build_explore_todo_branch_plan,
                resolve_todo_branch_plan_gate,
            )
            from ..control_plane.todos.list_readback import list_goal_todos

            resource_capacities = parse_resource_counts(
                args.resource_capacity,
                flag_name="--resource-capacity",
            )
            resource_usage = parse_resource_counts(
                args.resource_usage,
                flag_name="--resource-usage",
            )
            orchestration = _goal_orchestration_boundary(
                registry if same_source else load_registry(source_registry),
                goal_id=args.goal_id, runtime_root=runtime_root)
            gate = resolve_todo_branch_plan_gate(orchestration, requested_width=args.width)
            if gate["state"] == GATE_STATE_DISABLED:
                # Short-circuit before goal-state projection so disabled and
                # unregistered goals both get the explicit opt-in packet
                # instead of a state-file resolution error.
                payload = build_explore_todo_branch_plan(
                    goal_id=args.goal_id,
                    todos=[],
                    agent_id=args.agent_id,
                    orchestration=orchestration,
                    width=args.width,
                    resource_capacities=resource_capacities,
                    resource_usage=resource_usage,
                )
            else:
                projection = projection_for(args, runtime_root=runtime_root)
                todo_payload = list_goal_todos(
                    registry_path=registry_path,
                    goal_id=args.goal_id,
                    role="agent",
                    status="open",
                    agent_id=args.agent_id,
                    include_acceptance=False,
                )
                payload = build_explore_todo_branch_plan(
                    goal_id=args.goal_id,
                    todos=[item for item in todo_payload.get("todos") or [] if isinstance(item, dict)],
                    projection=projection,
                    agent_id=args.agent_id,
                    orchestration=orchestration,
                    width=args.width,
                    allow_unscoped_parallel=bool(args.allow_unscoped_parallel),
                    scheduler_strategy=args.scheduler_strategy,
                    scheduler_load=args.scheduler_load,
                    resource_capacities=resource_capacities,
                    resource_usage=resource_usage,
                )
                payload["todo_source"] = {
                    "source": todo_payload.get("source"),
                    "state_file": todo_payload.get("state_file"),
                    "todo_count": todo_payload.get("todo_count"),
                }
        elif args.explore_command == "worker-branch-plan":
            from ..capabilities.explore.harness_gate import GATE_STATE_DISABLED
            from ..capabilities.explore.resource_portfolio import parse_resource_counts
            from ..capabilities.explore.worker_branch_plan import (
                build_explore_worker_branch_plan,
                resolve_explore_harness_gate,
            )
            from ..control_plane.todos.list_readback import list_goal_todos

            resource_capacities = parse_resource_counts(
                args.resource_capacity,
                flag_name="--resource-capacity",
            )
            resource_usage = parse_resource_counts(
                args.resource_usage,
                flag_name="--resource-usage",
            )
            orchestration = _goal_orchestration_boundary(
                registry if same_source else load_registry(source_registry),
                goal_id=args.goal_id, runtime_root=runtime_root)
            gate = resolve_explore_harness_gate(orchestration, requested_width=args.worker_width)
            if gate["state"] == GATE_STATE_DISABLED:
                # Short-circuit before goal-state projection so disabled and
                # unregistered goals both get the explicit opt-in packet
                # instead of a state-file resolution error.
                payload = build_explore_worker_branch_plan(
                    goal_id=args.goal_id,
                    todos=[],
                    agent_id=args.agent_id,
                    orchestration=orchestration,
                    worker_width=args.worker_width,
                    resource_capacities=resource_capacities,
                    resource_usage=resource_usage,
                )
            else:
                projection = projection_for(args, runtime_root=runtime_root)
                todo_payload = list_goal_todos(
                    registry_path=registry_path,
                    goal_id=args.goal_id,
                    role="agent",
                    status="open",
                    agent_id=args.agent_id,
                    include_acceptance=False,
                )
                router_state = None
                if getattr(args, "router_state", None):
                    router_state = json.loads(Path(args.router_state).read_text(encoding="utf-8-sig"))
                load_profile = None
                if getattr(args, "load_profile", None):
                    load_profile = json.loads(Path(args.load_profile).read_text(encoding="utf-8-sig"))
                payload = build_explore_worker_branch_plan(
                    goal_id=args.goal_id,
                    todos=[item for item in todo_payload.get("todos") or [] if isinstance(item, dict)],
                    projection=projection,
                    agent_id=args.agent_id,
                    orchestration=orchestration,
                    worker_width=args.worker_width,
                    max_todos_per_branch=args.max_todos_per_branch,
                    scheduler_load=args.scheduler_load,
                    allow_unscoped_parallel=bool(args.allow_unscoped_parallel),
                    harness_profile=args.harness_profile,
                    branch_fill_policy=args.branch_fill_policy,
                    marginal_score_floor=args.marginal_score_floor,
                    router_state=router_state,
                    load_profile=load_profile,
                    resource_capacities=resource_capacities,
                    resource_usage=resource_usage,
                )
                payload["todo_source"] = {
                    "source": todo_payload.get("source"),
                    "state_file": todo_payload.get("state_file"),
                    "todo_count": todo_payload.get("todo_count"),
                }
        elif args.explore_command == "yardstick-fidelity":
            from ..capabilities.explore.quantitative_planning import build_goal_yardstick_fidelity

            profiles_override = (
                json.loads(Path(args.profiles_json).read_text(encoding="utf-8-sig"))
                if getattr(args, "profiles_json", None)
                else None
            )
            payload = build_goal_yardstick_fidelity(
                runtime_root=runtime_root,
                goal_id=args.goal_id,
                node_id=getattr(args, "node_id", None),
                todo_id=getattr(args, "todo_id", None),
                agent_id=getattr(args, "agent_id", None),
                frontier_k=getattr(args, "frontier_k", None),
                profiles_override=profiles_override,
            )
        elif args.explore_command == "evolutionary-plan":
            from ..capabilities.explore.quantitative_planning import build_goal_evolutionary_population

            profiles_override = (
                json.loads(Path(args.profiles_json).read_text(encoding="utf-8-sig"))
                if getattr(args, "profiles_json", None)
                else None
            )
            payload = build_goal_evolutionary_population(
                runtime_root=runtime_root,
                goal_id=args.goal_id,
                node_id=getattr(args, "node_id", None),
                todo_id=getattr(args, "todo_id", None),
                agent_id=getattr(args, "agent_id", None),
                elite_limit=getattr(args, "elite_limit", None),
                crossover_limit=getattr(args, "crossover_limit", None),
                mutation_limit=getattr(args, "mutation_limit", None),
                profiles_override=profiles_override,
            )
        elif args.explore_command == "plateau-gate":
            from ..capabilities.explore.quantitative_planning import build_goal_trajectory_plateau

            profiles_override = (
                json.loads(Path(args.profiles_json).read_text(encoding="utf-8-sig"))
                if getattr(args, "profiles_json", None)
                else None
            )
            payload = build_goal_trajectory_plateau(
                runtime_root=runtime_root,
                goal_id=args.goal_id,
                node_id=getattr(args, "node_id", None),
                todo_id=getattr(args, "todo_id", None),
                agent_id=getattr(args, "agent_id", None),
                min_stall_steps=getattr(args, "min_stall_steps", None),
                theoretical_bound=getattr(args, "theoretical_bound", None),
                profiles_override=profiles_override,
            )
        elif args.explore_command == "checkpoint-ratchet":
            from ..capabilities.explore.checkpoint_ratchet import run_goal_checkpoint_ratchet
            from ..control_plane.todos.list_readback import list_goal_todos

            profiles_doc = json.loads(Path(args.profiles_json).read_text(encoding="utf-8-sig"))
            if not isinstance(profiles_doc, dict):
                raise ValueError("--profiles-json must contain a JSON object")
            resolved_node = str(profiles_doc.get("node_id") or args.node_id or "node:checkpoint_ratchet").strip()
            eval_cmd: list[str] | None = None
            if getattr(args, "eval_cmd_json", None):
                parsed_cmd = json.loads(args.eval_cmd_json)
                if not isinstance(parsed_cmd, list) or not all(isinstance(x, str) for x in parsed_cmd):
                    raise ValueError("--eval-cmd-json must decode to a JSON list of strings")
                eval_cmd = parsed_cmd
            open_remaining = getattr(args, "open_todos_remaining", None)
            if open_remaining is None:
                todo_payload = list_goal_todos(
                    registry_path=registry_path,
                    goal_id=args.goal_id,
                    role="agent",
                    status="open",
                    agent_id=getattr(args, "agent_id", None),
                    include_acceptance=False,
                )
                open_remaining = len([t for t in todo_payload.get("todos") or [] if isinstance(t, dict)])
            bound_val = (
                args.theoretical_bound
                if getattr(args, "theoretical_bound", None) is not None
                else profiles_doc.get("theoretical_bound")
            )
            payload = run_goal_checkpoint_ratchet(
                runtime_root=runtime_root,
                workspace_dir=Path(args.workspace_dir),
                goal_id=args.goal_id,
                node_id=resolved_node,
                authoritative=profiles_doc.get("authoritative"),  # type: ignore[arg-type]
                proxy=profiles_doc.get("proxy"),
                checkpoint_id=args.checkpoint_id,
                candidate_ref=getattr(args, "candidate_ref", None),
                todo_id=getattr(args, "todo_id", None),
                verification_passed=getattr(args, "verification_passed", None),
                authoritative_value=getattr(args, "authoritative_value", None),
                repeat_authoritative_values=list(getattr(args, "repeat_authoritative_value", []) or []),
                proxy_value=getattr(args, "proxy_value", None),
                token_cost=getattr(args, "token_cost", None),
                mechanism_family=getattr(args, "mechanism_family", None),
                summary=getattr(args, "summary", None),
                eval_cmd=eval_cmd,
                eval_timeout_seconds=float(getattr(args, "eval_timeout_seconds", 60.0)),
                open_todos_remaining=int(open_remaining),
                is_terminal_boundary=getattr(args, "terminal_boundary", None),
                min_stall_steps=getattr(args, "min_stall_steps", None),
                theoretical_bound=float(bound_val) if bound_val is not None else None,
                calibration_repeats=profiles_doc.get("calibration_repeats"),
                fork_on_verification_failure=getattr(args, "fork_on_verification_failure", None),
                fork_on_incumbent_regression=getattr(args, "fork_on_incumbent_regression", None),
                execute=bool(getattr(args, "execute", False)),
            )
        elif args.explore_command in FEISHU_SINK_EXPLORE_COMMANDS:
            from ..extensions.lark.presentation.explore_singleflight import default_lark_explore_config_path

            config_path = (
                Path(args.config_path).expanduser()
                if getattr(args, "config_path", None)
                else default_lark_explore_config_path(source_registry)
            )
            payload = handle_explore_feishu_command(
                args,
                config_path=config_path,
                runtime_root=runtime_root,
                projection_for=projection_for,
            )
        else:
            raise ValueError(f"unknown explore command: {args.explore_command}")
        if source_runtime_route is not None:
            payload["source_runtime_route"] = compact_goal_source_runtime_route(
                source_runtime_route
            )
        if activation is not None and payload.get("ok"):
            payload["extension_activation"] = activation
    except Exception as exc:
        payload = {
            "ok": False,
            "schema_version": "loopx_explore_error_v0",
            "error": str(exc),
        }
    print_payload(payload, fmt, render_explore_markdown)
    return 0 if payload.get("ok") else 1
