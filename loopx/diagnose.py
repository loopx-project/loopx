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
    plan_diagnosis,
    project_goals,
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


def _prepare_goal(
    *,
    item: Mapping[str, object] | None,
    synthetic_contract_item: bool,
    quota: Mapping[str, object],
    registry_path: Path,
    limit: int,
    agent_id: str | None,
    runtime_root_override: str | None,
    capability_args: str,
) -> tuple[dict[str, object], list[str]]:
    goal_id = str((item or {}).get("goal_id") or quota.get("goal_id") or "")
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
        capability_args=capability_args,
    )
    if retry_agents:
        guidance = "Choose the intended registered agent and rerun diagnose with its --agent-id."
        if len(retry_agents) > limit:
            guidance += f" Showing {limit} of {len(retry_agents)} agents. Increase --limit for more."
        quota = {
            **quota,
            "reason": "This diagnosis omitted --agent-id. Heartbeat freshness is unknown.",
            "recommended_action": guidance,
        }
    return {"item": item, "quota": quota, "retry_commands": commands if retry_agents else None}, commands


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
    plan = plan_diagnosis(status_payload, goal_id, limit, _resolve("STATUS_CONTRACT_SIGNAL_LIMIT"))
    targets = plan["targets"]
    rows = []
    commands = []
    # Even an empty page needs a selected, unscoped connection diagnostic.
    for target in targets or [None]:
        item = target["item"] if target else None
        synthetic = bool(target and target["synthetic"])
        if not target:
            quota = {"ok": True, "goal_id": "", "agent_id": agent_id, "should_run": False}
        elif synthetic:
            quota = _synthetic_contract_quota(item, agent_id=agent_id)
        else:
            quota = _quota_for_goal(
                status_payload, target["goal_id"], agent_id=agent_id,
                available_capabilities=available_capabilities,
            )
        row, actions = _prepare_goal(
            item=item, synthetic_contract_item=synthetic, quota=quota, registry_path=registry_path,
            runtime_root_override=runtime_root_override, limit=limit, agent_id=agent_id,
            capability_args=capability_args,
        )
        rows.append(row)
        commands.append(actions)

    packets, overview_contract = project_goals(status_payload.get("ok"), plan["failed_goals"], rows)
    for packet, actions in zip(packets, commands, strict=True):
        packet.update(agent_id=agent_id, available_capabilities=list(normalized_capabilities),
                      agent_reasoning_checklist=AGENT_REASONING_CHECKLIST, agent_commands=actions)
    selected = packets[0]
    goal_packets = packets if targets else []
    project_root = None
    for packet, target in zip(goal_packets, targets, strict=True):
        if target["unregistered"]:
            project_root = project_root or _resolve("registry_project_root")(registry_path)
            state = _resolve("orphaned_goal_state_projection")(project_root, target["goal_id"])
            if state is not None:
                _apply_orphaned_goal_state_diagnosis(
                    packet, state, registry_path=registry_path, project_root=project_root,
                )

    contract = _as_mapping(status_payload.get("contract"))
    orphaned_connection = _resolve("ORPHANED_GOAL_STATE_CONNECTION")
    contract_errors, contract_warnings = plan["errors"], plan["warnings"]
    diagnosis_blocked = any(p.get("machine_signal") == orphaned_connection for p in goal_packets)
    goal_overviews = list(goal_packets)
    if goal_overviews:
        goal_overviews[0] = {**selected, "interaction_contract": overview_contract}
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
