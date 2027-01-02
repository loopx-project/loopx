from __future__ import annotations

import argparse
from importlib import import_module
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

_LAZY_IMPORTS: dict[str, tuple[str, str]] = {
    "load_goal_from_registry": ("loopx.agent_registry", "load_goal_from_registry"),
    "require_registered_agent_id": ("loopx.agent_registry", "require_registered_agent_id"),
    "collect_agent_execution_facts": ("loopx.control_plane.agents.execution_facts", "collect_agent_execution_facts"),
    "build_agent_management_projection": (
        "loopx.control_plane.agents.management_projection",
        "build_agent_management_projection",
    ),
    "build_supervisor_observation_packet": (
        "loopx.control_plane.agents.supervisor",
        "build_supervisor_observation_packet",
    ),
    "build_supervisor_prompt": ("loopx.control_plane.agents.supervisor", "build_supervisor_prompt"),
    "peer_supervisor_for_goal": ("loopx.control_plane.agents.supervisor", "peer_supervisor_for_goal"),
    "render_supervisor_observation_markdown": (
        "loopx.control_plane.agents.supervisor",
        "render_supervisor_observation_markdown",
    ),
    "render_supervisor_prompt_markdown": (
        "loopx.control_plane.agents.supervisor",
        "render_supervisor_prompt_markdown",
    ),
    "load_supervisor_event_projection": (
        "loopx.control_plane.agents.supervisor_events",
        "load_supervisor_event_projection",
    ),
    "record_supervisor_proposal": ("loopx.control_plane.agents.supervisor_events", "record_supervisor_proposal"),
    "record_supervisor_receipt": ("loopx.control_plane.agents.supervisor_events", "record_supervisor_receipt"),
    "render_supervisor_event_markdown": (
        "loopx.control_plane.agents.supervisor_events",
        "render_supervisor_event_markdown",
    ),
    "supervisor_event_log_path": ("loopx.control_plane.agents.supervisor_events", "supervisor_event_log_path"),
    "build_agent_scoped_evidence_log": (
        "loopx.control_plane.runtime.agent_evidence_history",
        "build_agent_scoped_evidence_log",
    ),
    "build_agent_scoped_evidence_logs_batch": (
        "loopx.control_plane.runtime.agent_evidence_history",
        "build_agent_scoped_evidence_logs_batch",
    ),
    "goal_history_runs": ("loopx.control_plane.runtime.agent_evidence_history", "goal_history_runs"),
    "collect_history": ("loopx.history", "collect_history"),
    "load_registry": ("loopx.history", "load_registry"),
    "resolve_runtime_root": ("loopx.paths", "resolve_runtime_root"),
    "validate_goal_id_path_segment": ("loopx.paths", "validate_goal_id_path_segment"),
    "load_rollout_events": ("loopx.rollout_event_log", "load_rollout_events"),
    "rollout_event_log_path": ("loopx.rollout_event_log", "rollout_event_log_path"),
    "collect_status": ("loopx.status", "collect_status"),
    "fallback_global_registry": ("loopx.cli_commands.support_control_registry", "fallback_global_registry"),
    "resolve_heartbeat_active_state": ("loopx.cli_commands.support_control_registry", "resolve_heartbeat_active_state"),
}


def _resolve(name: str) -> Any:
    if name in globals():
        return globals()[name]
    target = _LAZY_IMPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr_name = target
    return getattr(import_module(module_name), attr_name)


def __getattr__(name: str) -> Any:
    return _resolve(name)


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_LAZY_IMPORTS))


PrintPayload = Callable[
    [dict[str, object], str, Callable[[dict[str, object]], str]],
    None,
]
FormatSelector = Callable[..., str]
AddFormat = Callable[[argparse.ArgumentParser], None]

SUPERVISOR_CONTROL_COMMANDS = {
    "supervisor-event",
    "supervisor-observe",
    "supervisor-prompt",
}
MAX_SUPERVISOR_PROJECTION_PAGES = 64


def _hydrate_supervised_agent_projection(
    status_payload: dict[str, object],
    *,
    runtime_root: Path,
    supervised_agents: list[str],
) -> dict[str, object]:
    """Walk off-page agent_management_projection pages so large fleets are fully observed before O(1) ranking."""

    if not supervised_agents:
        return status_payload
    raw_projection = status_payload.get("agent_management_projection")
    if not isinstance(raw_projection, dict):
        return status_payload
    raw_agents = raw_projection.get("agents")
    if not isinstance(raw_agents, list) or not raw_agents:
        return status_payload
    source_summary = raw_projection.get("source_summary")
    merged_agents: list[dict[str, object]] = [
        dict(row) for row in raw_agents if isinstance(row, dict)
    ]
    target_ids = {
        agent.strip()
        for agent in supervised_agents
        if isinstance(agent, str) and agent.strip()
    }
    if not target_ids:
        return status_payload
    initial_seen = {
        str(row.get("agent_id") or "").strip()
        for row in merged_agents
        if str(row.get("agent_id") or "").strip()
    }
    if target_ids.issubset(initial_seen):
        return status_payload
    execution_facts = _resolve("collect_agent_execution_facts")(
        runtime_root=runtime_root,
        status_payload=status_payload,
    )
    merged_agents = []
    seen_ids = set()
    cursor: str | None = None
    build_projection = _resolve("build_agent_management_projection")
    for _ in range(MAX_SUPERVISOR_PROJECTION_PAGES + 1):
        page = build_projection(
            status_payload,
            execution_facts=execution_facts,
            after_agent_id=cursor,
        )
        page_agents = page.get("agents") if isinstance(page, dict) else None
        if not isinstance(page_agents, list) or not page_agents:
            break
        next_cursor = cursor or ""
        added = 0
        for row in page_agents:
            if not isinstance(row, dict):
                continue
            agent_id = str(row.get("agent_id") or "").strip()
            if not agent_id:
                continue
            if agent_id > next_cursor:
                next_cursor = agent_id
            if agent_id not in seen_ids:
                seen_ids.add(agent_id)
                merged_agents.append(dict(row))
                added += 1
        if target_ids.issubset(seen_ids) or added == 0 or next_cursor == (cursor or ""):
            break
        cursor = next_cursor
    updated_summary = dict(source_summary) if isinstance(source_summary, dict) else {}
    updated_summary["projected_agent_count"] = len(merged_agents)
    updated_projection = dict(raw_projection)
    updated_projection["agents"] = merged_agents
    updated_projection["source_summary"] = updated_summary
    updated_status = dict(status_payload)
    updated_status["agent_management_projection"] = updated_projection
    return updated_status


def register_supervisor_control_commands(
    subparsers: argparse._SubParsersAction,
    add_subcommand_format: AddFormat,
) -> None:
    prompt_parser = subparsers.add_parser(
        "supervisor-prompt",
        help="Generate the dedicated prompt for an opt-in proposal-only peer supervisor.",
    )
    add_subcommand_format(prompt_parser)
    prompt_parser.add_argument("--goal-id", required=True, help="Stable LoopX goal id.")
    prompt_parser.add_argument(
        "--agent-id",
        required=True,
        help="Registered peer configured as coordination.supervisor.agent_id.",
    )
    prompt_parser.add_argument(
        "--active-state",
        help="Active goal state file. Defaults to the registry goal state_file.",
    )
    prompt_parser.add_argument(
        "--cli-bin",
        default="loopx",
        help="Command name embedded in generated observation commands.",
    )

    observe_parser = subparsers.add_parser(
        "supervisor-observe",
        help="Build one read-only supervisor packet over peer status and evidence.",
    )
    add_subcommand_format(observe_parser)
    observe_parser.add_argument("--goal-id", required=True, help="Stable LoopX goal id.")
    observe_parser.add_argument(
        "--agent-id",
        required=True,
        help="Registered peer configured as coordination.supervisor.agent_id.",
    )
    observe_parser.add_argument(
        "--peer-offset",
        type=int,
        default=0,
        help="Zero-based offset into the ranked supervised peer list for bounded pagination.",
    )
    observe_parser.add_argument(
        "--peer-order-digest",
        default=None,
        help="Ranked peer-order digest from page 0 required when paginating with --peer-offset > 0.",
    )

    event_parser = subparsers.add_parser(
        "supervisor-event",
        help="Preview, append, or read durable supervisor proposals and host receipts.",
    )
    add_subcommand_format(event_parser)
    event_parser.add_argument(
        "supervisor_event_action",
        choices=("propose", "receipt", "list"),
    )
    event_parser.add_argument("--goal-id", required=True)
    event_parser.add_argument(
        "--agent-id",
        required=True,
        help="Registered peer configured as coordination.supervisor.agent_id.",
    )
    event_parser.add_argument(
        "--decision-json",
        help="Local JSON object for `propose`; its path is never recorded.",
    )
    event_parser.add_argument(
        "--receipt-json",
        help="Local JSON object for `receipt`; its path is never recorded.",
    )
    event_parser.add_argument(
        "--execute",
        action="store_true",
        help="Append the validated event. Omit for a no-write preview.",
    )


def _configured_supervisor(
    *,
    registry_path: Path,
    goal_id: str,
    agent_id: str,
    disabled_message: str = "peer supervisor is disabled for this goal",
) -> tuple[str, dict[str, object]]:
    normalized_agent_id = _resolve("require_registered_agent_id")(
        registry_path=registry_path,
        goal_id=goal_id,
        agent_id=agent_id,
        field="agent_id",
    )
    supervisor = _resolve("peer_supervisor_for_goal")(
        _resolve("load_goal_from_registry")(registry_path, goal_id)
    )
    if supervisor is None:
        raise ValueError(disabled_message)
    if supervisor.get("agent_id") != normalized_agent_id:
        raise ValueError(
            f"agent_id={normalized_agent_id!r} is not the configured supervisor; "
            f"supervisor_agent={supervisor.get('agent_id')!r}"
        )
    return normalized_agent_id, supervisor


def handle_supervisor_control_command(
    args: argparse.Namespace,
    *,
    registry_path: Path,
    registry_was_supplied: bool,
    print_payload: PrintPayload,
    output_format: FormatSelector,
) -> int | None:
    if args.command not in SUPERVISOR_CONTROL_COMMANDS:
        return None

    if args.command == "supervisor-prompt":
        goal_id = args.goal_id
        try:
            goal_id = _resolve("validate_goal_id_path_segment")(args.goal_id)
            active_state, resolved_active_state, active_state_source = (
                _resolve("resolve_heartbeat_active_state")(
                    goal_id=goal_id,
                    active_state_arg=args.active_state,
                    registry_path=registry_path,
                    runtime_root_arg=args.runtime_root,
                    allow_global_goal_lookup_fallback=not registry_was_supplied,
                )
            )
            agent_registry_path = registry_path
            if active_state_source.startswith("registry:"):
                agent_registry_path = Path(active_state_source.removeprefix("registry:"))
            agent_id, supervisor = _configured_supervisor(
                registry_path=agent_registry_path,
                goal_id=goal_id,
                agent_id=args.agent_id,
                disabled_message=(
                    "peer supervisor is disabled; configure it with "
                    "loopx configure-goal --supervisor-agent ... --execute"
                ),
            )
            payload = _resolve("build_supervisor_prompt")(
                goal_id=goal_id,
                active_state=str(
                    resolved_active_state
                    or active_state
                    or "the registry-declared active state"
                ),
                supervisor=supervisor,
                cli_bin=args.cli_bin,
            )
        except Exception as exc:
            payload = {
                "ok": False,
                "goal_id": goal_id,
                "agent_id": args.agent_id,
                "error": str(exc),
            }
        print_payload(payload, output_format(args), _resolve("render_supervisor_prompt_markdown"))
        return 0 if payload.get("ok") else 1

    agent_registry_path = _resolve("fallback_global_registry")(registry_path, args.runtime_root)
    goal_id = args.goal_id
    try:
        goal_id = _resolve("validate_goal_id_path_segment")(args.goal_id)
        agent_id, supervisor = _configured_supervisor(
            registry_path=agent_registry_path,
            goal_id=goal_id,
            agent_id=args.agent_id,
        )
        registry = _resolve("load_registry")(agent_registry_path)
        runtime_root = _resolve("resolve_runtime_root")(
            registry,
            args.runtime_root,
            registry_path=agent_registry_path,
        )
        if args.command == "supervisor-observe":
            status_payload = _resolve("collect_status")(
                registry_path=agent_registry_path,
                runtime_root_override=str(runtime_root),
                limit=5,
                goal_id=goal_id,
            )
            status_payload = _hydrate_supervised_agent_projection(
                status_payload,
                runtime_root=runtime_root,
                supervised_agents=list(supervisor.get("supervised_agents") or []),
            )
            rollout_events = _resolve("load_rollout_events")(
                _resolve("rollout_event_log_path")(runtime_root, goal_id),
                limit=400,
            )
            history_runs = _resolve("goal_history_runs")(
                _resolve("collect_history")(
                    registry_path=agent_registry_path,
                    runtime_root=runtime_root,
                    goal_id=goal_id,
                    limit=80,
                ),
                goal_id,
            )
            raw_supervised = supervisor.get("supervised_agents")
            supervised_agents = (
                list(raw_supervised)
                if isinstance(raw_supervised, (list, tuple))
                else []
            )
            if "build_agent_scoped_evidence_log" in globals():
                build_evidence_log = _resolve("build_agent_scoped_evidence_log")
                evidence_logs = {
                    peer: build_evidence_log(
                        goal_id=goal_id,
                        agent_id=peer,
                        rollout_events=rollout_events,
                        history_runs=history_runs,
                        limit=6,
                    )
                    for peer in supervised_agents
                }
            else:
                build_evidence_logs_batch = _resolve("build_agent_scoped_evidence_logs_batch")
                evidence_logs = build_evidence_logs_batch(
                    goal_id=goal_id,
                    agent_ids=supervised_agents,
                    rollout_events=rollout_events,
                    history_runs=history_runs,
                    limit=6,
                )
            peer_offset = int(getattr(args, "peer_offset", 0) or 0)
            if peer_offset < 0:
                raise ValueError("peer_offset must be a non-negative integer")
            peer_order_digest = getattr(args, "peer_order_digest", None)
            payload = _resolve("build_supervisor_observation_packet")(
                goal_id=goal_id,
                supervisor=supervisor,
                status_payload=status_payload,
                evidence_logs=evidence_logs,
                peer_offset=peer_offset,
                peer_order_digest=peer_order_digest,
            )
            from ..control_plane.agents.lark_inbox_binding_doctor import (
                inspect_goal_lark_inbox_binding_drifts,
            )

            inbox_drifts = inspect_goal_lark_inbox_binding_drifts(
                registry_path=agent_registry_path,
                goal_id=args.goal_id,
                agent_ids=supervisor.get("supervised_agents") or None,
            )
            if inbox_drifts:
                payload["lark_inbox_binding_drifts"] = inbox_drifts
                warnings = list(payload.get("warnings") or [])
                for item in inbox_drifts:
                    tag = f"lark_inbox_binding_drifted:{item['target']}:{item['status']}"
                    if tag not in warnings:
                        warnings.append(tag)
                payload["warnings"] = warnings
            renderer = _resolve("render_supervisor_observation_markdown")
        else:
            log_path = _resolve("supervisor_event_log_path")(runtime_root, goal_id)
            if args.supervisor_event_action == "list":
                if args.execute or args.decision_json or args.receipt_json:
                    raise ValueError("list does not accept event JSON or --execute")
                payload = _resolve("load_supervisor_event_projection")(log_path, goal_id=goal_id)
            elif args.supervisor_event_action == "propose":
                if not args.decision_json or args.receipt_json:
                    raise ValueError("propose requires only --decision-json")
                decision = json.loads(Path(args.decision_json).read_text(encoding="utf-8"))
                payload = _resolve("record_supervisor_proposal")(
                    log_path=log_path,
                    goal_id=goal_id,
                    supervisor=supervisor,
                    decision=decision,
                    execute=bool(args.execute),
                )
            else:
                if not args.receipt_json or args.decision_json:
                    raise ValueError("receipt requires only --receipt-json")
                receipt = json.loads(Path(args.receipt_json).read_text(encoding="utf-8"))
                payload = _resolve("record_supervisor_receipt")(
                    log_path=log_path,
                    goal_id=goal_id,
                    receipt=receipt,
                    execute=bool(args.execute),
                )
            payload.setdefault("goal_id", goal_id)
            payload.setdefault("supervisor_agent_id", agent_id)
            renderer = _resolve("render_supervisor_event_markdown")
    except Exception as exc:
        payload = {
            "ok": False,
            "goal_id": goal_id,
            "supervisor_agent_id": args.agent_id,
            "error": str(exc),
        }
        if args.command == "supervisor-observe":
            payload["schema_version"] = "supervisor_observation_v0"
        renderer = (
            _resolve("render_supervisor_observation_markdown")
            if args.command == "supervisor-observe"
            else _resolve("render_supervisor_event_markdown")
        )
    print_payload(payload, output_format(args), renderer)
    return 0 if payload.get("ok") else 1
