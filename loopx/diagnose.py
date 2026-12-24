"""Agent-facing LoopX diagnosis packet builder."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from importlib import import_module
from pathlib import Path
import shlex

from .control_plane.status.diagnose_projection import (
    SYNTHETIC_CONTRACT_GOAL_ID as SYNTHETIC_CONTRACT_GOAL_ID,
    _as_items as _as_items,
    _as_mapping as _as_mapping,
    _attention_items as _attention_items,
    _attention_packet_key as _attention_packet_key,
    _compact_interaction_contract as _compact_interaction_contract,
    _compact_quota_signals as _compact_quota_signals,
    _compact_scheduler_hint as _compact_scheduler_hint,
    _compact_text_signals as _compact_text_signals,
    _first_agent_todo_text as _first_agent_todo_text,
    _first_text as _first_text,
    _first_user_question as _first_user_question,
    _goal_ids_for_packet as _goal_ids_for_packet,
    _goal_ids_from_items as _goal_ids_from_items,
    _goal_list_view as _goal_list_view,
    _interaction_user_required as _interaction_user_required,
    _is_synthetic_contract_item as _is_synthetic_contract_item,
    _machine_signal as _machine_signal,
    _open_count as _open_count,
    _quota_user_action_required as _quota_user_action_required,
    _quota_user_open_count as _quota_user_open_count,
    _registered_goal_ids as _registered_goal_ids,
    _scoped_contract_failed_goal_ids as _scoped_contract_failed_goal_ids,
    _select_attention_item as _select_attention_item,
    _todo_summary as _todo_summary,
    _unregistered_goal_ids as _unregistered_goal_ids,
)

_LAZY_IMPORTS: dict[str, tuple[str, str]] = {
    "ORPHANED_GOAL_STATE_CONNECTION": (
        ".control_plane.goals.orphaned_goal_state",
        "ORPHANED_GOAL_STATE_CONNECTION",
    ),
    "ORPHANED_GOAL_STATE_REASON": (
        ".control_plane.goals.orphaned_goal_state",
        "ORPHANED_GOAL_STATE_REASON",
    ),
    "orphaned_goal_state_gate": (
        ".control_plane.goals.orphaned_goal_state",
        "orphaned_goal_state_gate",
    ),
    "orphaned_goal_state_projection": (
        ".control_plane.goals.orphaned_goal_state",
        "orphaned_goal_state_projection",
    ),
    "EffectiveAction": (".control_plane.quota.effective_action", "EffectiveAction"),
    "GENERIC_CLI_OUTER_CONTROLLER_SCHEDULER_CONTEXT": (
        ".control_plane.scheduler.execution_context",
        "GENERIC_CLI_OUTER_CONTROLLER_SCHEDULER_CONTEXT",
    ),
    "render_scheduler_execution_args": (
        ".control_plane.scheduler.execution_context",
        "render_scheduler_execution_args",
    ),
    "STATUS_CONTRACT_SIGNAL_LIMIT": (
        ".control_plane.status.contract_projection",
        "STATUS_CONTRACT_SIGNAL_LIMIT",
    ),
    "normalize_required_capabilities": (
        ".control_plane.todos.contract",
        "normalize_required_capabilities",
    ),
    "registry_project_root": (".paths", "registry_project_root"),
    "USER_DIAGNOSE_PROMPT": (
        ".presentation.renderers.diagnose_markdown",
        "USER_DIAGNOSE_PROMPT",
    ),
    "_goal_frontier_projection_line": (
        ".presentation.renderers.diagnose_markdown",
        "_goal_frontier_projection_line",
    ),
    "_scheduler_hint_line": (
        ".presentation.renderers.diagnose_markdown",
        "_scheduler_hint_line",
    ),
    "render_diagnosis_markdown": (
        ".presentation.renderers.diagnose_markdown",
        "render_diagnosis_markdown",
    ),
    "render_available_capability_args": (
        ".project_prompt",
        "render_available_capability_args",
    ),
    "build_quota_should_run": (".quota", "build_quota_should_run"),
    "collect_status": (".status", "collect_status"),
}


def _resolve(name: str) -> object:
    if name in globals():
        return globals()[name]
    module_name, attr_name = _LAZY_IMPORTS[name]
    return getattr(import_module(module_name, __package__), attr_name)


def __getattr__(name: str) -> object:
    if name in _LAZY_IMPORTS:
        return _resolve(name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

DIAGNOSIS_SCHEMA_VERSION = "loopx_agent_diagnosis_packet_v0"
PACKET_KIND = "agent_reasoning_evidence_packet"
ORPHANED_GOAL_STATE_RECOMMENDED_ACTION = (
    "inspect the listed orphaned state and preview its backup; do not bootstrap "
    "until an operator explicitly resolves it"
)
AGENT_REASONING_CHECKLIST = [
    "判断 LoopX 本身是否健康：registry/status/quota 是否能读，是否存在 stale projection 或 contract error。",
    "判断当前 goal 是否已连接：若没有 registry goal 或 attention item，先接入而不是猜任务。",
    "判断是否存在 user/controller gate：开放 user todo、operator_question、interaction_contract.user_channel 都要纳入判断。",
    "判断是否可自主推进：只有在用户 gate 不阻塞所选路径、quota 允许、goal_boundary 允许、且有明确 agent todo/recommended_action 时才推进。",
    "判断是否应先自修复：state_projection_gap、stale action、todo 投影缺口优先于普通 delivery。",
    "向用户汇报时给出自己的结论，不要把 machine_signals 当成最终裁决；引用具体 evidence 字段说明理由。",
]


def _orphaned_goal_state_for_diagnosis(
    status_payload: Mapping[str, object],
    *,
    registry_path: Path,
    goal_id: str,
) -> dict[str, object] | None:
    """Detect an orphan only when the status snapshot says the Goal is unregistered."""
    if goal_id not in _unregistered_goal_ids(status_payload):
        return None
    projection = _resolve("orphaned_goal_state_projection")(
        _resolve("registry_project_root")(registry_path), goal_id
    )
    return dict(projection) if projection is not None else None


def _quota_for_goal(
    status_payload: dict[str, object],
    goal_id: str,
    *,
    agent_id: str | None,
    available_capabilities: object = None,
) -> dict[str, object]:
    try:
        result = _resolve("build_quota_should_run")(
            status_payload,
            goal_id=goal_id,
            agent_id=agent_id,
            available_capabilities=available_capabilities,
            scheduler_execution_context=_resolve(
                "GENERIC_CLI_OUTER_CONTROLLER_SCHEDULER_CONTEXT"
            ),
        )
        return dict(result)
    except Exception as exc:  # diagnosis packets should preserve compact failure context.
        return {
            "ok": False,
            "goal_id": goal_id,
            "agent_id": agent_id,
            "error": str(exc),
            "should_run": False,
            "state": "diagnosis_quota_failed",
            "reason": str(exc),
        }


def _agent_commands(
    *,
    goal_id: str | None,
    registry_path: Path,
    limit: int,
    agent_ids: Sequence[str | None],
    runtime_root_override: str | None,
    available_capabilities: object = None,
    capability_args: str | None = None,
) -> list[str]:
    cli = f"loopx --registry {shlex.quote(str(registry_path))}"
    if runtime_root_override:
        cli += f" --runtime-root {shlex.quote(runtime_root_override)}"
    caps_arg = (
        capability_args
        if capability_args is not None
        else _resolve("render_available_capability_args")(available_capabilities)
    )
    scheduler_args = _resolve("render_scheduler_execution_args")(
        scheduler_execution_context=_resolve(
            "GENERIC_CLI_OUTER_CONTROLLER_SCHEDULER_CONTEXT"
        ),
    )
    goal_arg = f" --goal-id {shlex.quote(goal_id)}" if goal_id else ""
    bounded_limit = max(1, limit)
    commands = []
    for agent_id in agent_ids:
        agent_arg = f" --agent-id {shlex.quote(agent_id)}" if agent_id else ""
        commands.append(f"{cli} diagnose{goal_arg}{agent_arg}{caps_arg} --limit {bounded_limit}")
        commands.append(f"{cli} status{goal_arg}{agent_arg} --limit {bounded_limit}")
        if goal_id:
            commands.append(f"{cli} --format json quota should-run{goal_arg}{agent_arg}{caps_arg}{scheduler_args}")
    if goal_id:
        commands.append(f"{cli} history{goal_arg} --limit {bounded_limit}")
    return commands


def _synthetic_contract_quota(
    item: Mapping[str, object] | None,
    *,
    agent_id: str | None,
) -> dict[str, object]:
    item_map = _as_mapping(item)
    recommended_action = str(
        item_map.get("recommended_action")
        or "fix contract errors before advancing goal adapters"
    )
    return {
        "ok": False,
        "goal_id": str(item_map.get("goal_id") or SYNTHETIC_CONTRACT_GOAL_ID),
        "agent_id": agent_id,
        "decision": "skip",
        "should_run": False,
        "state": "blocked_health",
        "waiting_on": item_map.get("waiting_on") or "codex",
        "status": item_map.get("status") or "contract_check_failed",
        "source": "contract",
        "reason": recommended_action,
        "recommended_action": recommended_action,
    }


def _build_goal_packet(
    *,
    status_payload: Mapping[str, object],
    item: Mapping[str, object] | None,
    quota: Mapping[str, object],
    registry_path: Path,
    limit: int,
    agent_id: str | None,
    runtime_root_override: str | None = None,
    available_capabilities: object = None,
    normalized_capabilities: Sequence[str] | None = None,
    capability_args: str | None = None,
) -> dict[str, object]:
    goal_id = str((item or {}).get("goal_id") or quota.get("goal_id") or "")
    item_map = item or {}
    synthetic_contract_item = _is_synthetic_contract_item(item)
    # An unscoped observation alone cannot establish that a host heartbeat is stale.
    upgrade = _as_mapping(quota.get("automation_prompt_upgrade"))
    retry_agents: list[str] = []
    if (
        agent_id is None
        and not synthetic_contract_item
        and quota.get("effective_action")
        == _resolve("EffectiveAction").AUTOMATION_PROMPT_UPGRADE_REQUIRED
        and upgrade.get("registry_migration_required") is False
    ):
        retry_agents = [
            agent for agent in _as_items(upgrade.get("registered_agents"))
            if isinstance(agent, str) and agent.strip()
        ]
    commands = _agent_commands(
        goal_id=None if synthetic_contract_item else (goal_id or None),
        registry_path=registry_path,
        limit=limit,
        agent_ids=retry_agents[:limit] or [agent_id],
        runtime_root_override=runtime_root_override,
        available_capabilities=available_capabilities,
        capability_args=capability_args,
    )
    contract = _compact_interaction_contract(_as_mapping(quota.get("interaction_contract")))
    if retry_agents:
        guidance = "Choose the intended registered agent and rerun diagnose with its --agent-id."
        if len(retry_agents) > limit:
            guidance += f" Showing {limit} of {len(retry_agents)} agents. Increase --limit for more."
        quota = {
            **quota,
            "reason": "This diagnosis omitted --agent-id. Heartbeat freshness is unknown.",
            "recommended_action": guidance,
        }
        contract["agent_channel"] = {
            **_as_mapping(contract.get("agent_channel")), "primary_action": guidance,
        }
        contract["cli_channel"] = {
            **_as_mapping(contract.get("cli_channel")),
            "next_cli_actions": commands,
            "spend_policy": "No spend. Check quota with the intended registered agent first.",
        }
    user_summary = _todo_summary(quota, item_map, role="user")
    agent_summary = _todo_summary(quota, item_map, role="agent")
    capabilities = (
        list(normalized_capabilities)
        if normalized_capabilities is not None
        else _resolve("normalize_required_capabilities")(available_capabilities)
    )
    return {
        "goal_id": goal_id or None,
        "source": item_map.get("source"),
        "packet_role": "evidence_for_agent_reasoning",
        "machine_signal": _machine_signal(status_payload=status_payload, item=item or None, quota=quota),
        "machine_signals_are_not_final_verdict": True,
        "status": item_map.get("status"),
        "waiting_on": item_map.get("waiting_on"),
        "severity": item_map.get("severity"),
        "recommended_action": quota.get("recommended_action") or item_map.get("recommended_action"),
        "user_question": _first_user_question(quota, item_map),
        "todo_evidence": {
            "user_open_count": _open_count(user_summary),
            "agent_open_count": _open_count(agent_summary),
            "first_user_todo": _first_text(user_summary),
            "first_agent_todo": _first_agent_todo_text(quota, agent_summary),
        },
        "quota_signals": _compact_quota_signals(quota),
        "agent_id": agent_id,
        "available_capabilities": capabilities,
        "interaction_contract": contract,
        "work_lane_contract": dict(_as_mapping(quota.get("work_lane_contract"))),
        "goal_boundary": dict(_as_mapping(quota.get("goal_boundary"))),
        "projection_warnings": {
            "state_projection_gap": dict(_as_mapping(quota.get("state_projection_gap"))),
            "state_action_projection_warning": dict(_as_mapping(quota.get("state_action_projection_warning"))),
            "backlog_hygiene_warning": dict(_as_mapping(quota.get("backlog_hygiene_warning"))),
            "autonomous_replan_obligation": dict(_as_mapping(quota.get("autonomous_replan_obligation"))),
        },
        "agent_reasoning_checklist": AGENT_REASONING_CHECKLIST,
        "agent_commands": commands,
    }


def _apply_orphaned_goal_state_diagnosis(
    packet: dict[str, object],
    projection: Mapping[str, object],
    *,
    registry_path: Path,
    project_root: Path | None = None,
) -> None:
    commands = _as_items(packet.get("agent_commands"))
    status_command = str(commands[1]) if len(commands) > 1 else "loopx status"
    orphaned_connection = _resolve("ORPHANED_GOAL_STATE_CONNECTION")
    gate = _resolve("orphaned_goal_state_gate")(
        dict(projection),
        project=str(project_root or _resolve("registry_project_root")(registry_path)),
        command_prefix="loopx",
        status_command=status_command,
    )
    packet.update(
        {
            "machine_signal": orphaned_connection,
            "status": "blocked",
            "waiting_on": "operator",
            "severity": "high",
            "recommended_action": ORPHANED_GOAL_STATE_RECOMMENDED_ACTION,
            "user_question": "Resolve the orphaned Goal state before reconnecting this goal id.",
            "orphaned_goal_state": gate,
            "quota_signals": {
                "ok": False,
                "decision": "skip",
                "should_run": False,
                "state": orphaned_connection,
                "action_required": True,
                "requires_user_action": True,
                "open_count": 0,
                "reason": _resolve("ORPHANED_GOAL_STATE_REASON"),
                "recommended_action": ORPHANED_GOAL_STATE_RECOMMENDED_ACTION,
            },
            "agent_commands": [
                str(route.get("command"))
                for route in _as_items(gate.get("resolution_routes"))
                if isinstance(route, Mapping) and route.get("command")
            ],
        }
    )


def collect_diagnosis(
    *,
    registry_path: Path,
    runtime_root_override: str | None,
    limit: int,
    goal_id: str | None = None,
    agent_id: str | None = None,
    available_capabilities: object = None,
) -> dict[str, object]:
    """Collect a structured, agent-facing diagnosis packet without repeating scans."""
    limit = max(1, limit)
    registry_path = registry_path.expanduser()
    status_payload = dict(
        _resolve("collect_status")(
            registry_path=registry_path,
            runtime_root_override=runtime_root_override,
            limit=limit,
            goal_id=goal_id,
            available_capabilities=available_capabilities,
        )
    )
    normalized_capabilities = _resolve("normalize_required_capabilities")(
        available_capabilities
    )
    capability_args = _resolve("render_available_capability_args")(
        available_capabilities
    )
    attention_items = _attention_items(status_payload)
    item_by_key: dict[tuple[bool, str], Mapping[str, object]] = {}
    ordered_keys: list[tuple[bool, str]] = []
    for item in attention_items:
        key = _attention_packet_key(item)
        if key is None:
            continue
        item_by_key[key] = item
        if key not in ordered_keys and len(ordered_keys) < limit:
            ordered_keys.append(key)

    registered_goals = _registered_goal_ids(status_payload)
    unregistered_goals = _unregistered_goal_ids(status_payload)
    if goal_id:
        if (
            (False, goal_id) in item_by_key
            or goal_id in registered_goals
            or goal_id in unregistered_goals
        ):
            packet_keys = [(False, goal_id)]
        elif (True, goal_id) in item_by_key:
            packet_keys = [(True, goal_id)]
        else:
            packet_keys = [(False, goal_id)]
    else:
        packet_keys = ordered_keys

    project_root = (
        _resolve("registry_project_root")(registry_path)
        if unregistered_goals
        else None
    )

    goal_packets: list[dict[str, object]] = []
    packets_by_key: dict[tuple[bool, str], dict[str, object]] = {}
    for packet_key in packet_keys:
        is_synthetic, current_goal_id = packet_key
        current_item = item_by_key.get(packet_key)
        quota = (
            _synthetic_contract_quota(current_item, agent_id=agent_id)
            if is_synthetic
            else _quota_for_goal(
                status_payload,
                current_goal_id,
                agent_id=agent_id,
                available_capabilities=available_capabilities,
            )
        )
        packet = _build_goal_packet(
            status_payload=status_payload,
            item=current_item,
            quota=quota,
            registry_path=registry_path,
            runtime_root_override=runtime_root_override,
            limit=limit,
            agent_id=agent_id,
            normalized_capabilities=normalized_capabilities,
            capability_args=capability_args,
        )
        if not is_synthetic and current_goal_id in unregistered_goals and project_root is not None:
            orphaned_state = _resolve("orphaned_goal_state_projection")(
                project_root, current_goal_id
            )
            if orphaned_state is not None:
                _apply_orphaned_goal_state_diagnosis(
                    packet,
                    orphaned_state,
                    registry_path=registry_path,
                    project_root=project_root,
                )
        goal_packets.append(packet)
        packets_by_key[packet_key] = packet

    selected_key = packet_keys[0] if packet_keys else None
    selected = packets_by_key.get(selected_key) if selected_key is not None else None
    if selected is None:
        selected_item = item_by_key.get(selected_key) if selected_key is not None else None
        selected_goal_id = selected_key[1] if selected_key is not None else ""
        selected = _build_goal_packet(
            status_payload=status_payload,
            item=selected_item,
            quota={"ok": True, "goal_id": selected_goal_id, "agent_id": agent_id, "should_run": False},
            registry_path=registry_path,
            runtime_root_override=runtime_root_override,
            limit=limit,
            agent_id=agent_id,
            normalized_capabilities=normalized_capabilities,
            capability_args=capability_args,
        )

    contract = _as_mapping(status_payload.get("contract"))
    signal_limit = _resolve("STATUS_CONTRACT_SIGNAL_LIMIT")
    orphaned_connection = _resolve("ORPHANED_GOAL_STATE_CONNECTION")
    contract_errors = _compact_text_signals(contract.get("errors"), limit=signal_limit)
    contract_warnings = _compact_text_signals(contract.get("warnings"), limit=signal_limit)
    diagnosis_blocked = any(p.get("machine_signal") == orphaned_connection for p in goal_packets)
    goal_overviews = [_goal_list_view(p, selected=p is selected) for p in goal_packets]
    payload: dict[str, object] = {
        "ok": bool(status_payload.get("ok")) and not diagnosis_blocked,
        "schema_version": DIAGNOSIS_SCHEMA_VERSION,
        "packet_kind": PACKET_KIND,
        "agent_must_reason": True,
        "registry": str(registry_path),
        "runtime_root": status_payload.get("runtime_root"),
        "goal_id": goal_id,
        "agent_id": agent_id,
        "available_capabilities": list(normalized_capabilities),
        "selected_goal_id": selected.get("goal_id"),
        "status_ok": status_payload.get("ok"),
        "goal_count": status_payload.get("goal_count"),
        "goal_packet_count": len(goal_packets),
        "run_count": status_payload.get("run_count"),
        "attention_item_count": _as_mapping(status_payload.get("attention_queue")).get("item_count"),
        "selected": selected,
        "goals": goal_overviews,
        "status_summary": {
            "contract": contract.get("summary"),
            "contract_errors": contract_errors["items"],
            "contract_errors_total_count": contract_errors["total_count"],
            "contract_errors_truncated": contract_errors["truncated"],
            "contract_warnings": contract_warnings["items"],
            "contract_warnings_total_count": contract_warnings["total_count"],
            "contract_warnings_truncated": contract_warnings["truncated"],
            "global_registry": dict(_as_mapping(_as_mapping(status_payload.get("global_registry")).get("summary"))),
        },
        "user_prompt": _resolve("USER_DIAGNOSE_PROMPT"),
    }
    if diagnosis_blocked:
        payload["diagnosis_blocked_by"] = orphaned_connection
    return payload
