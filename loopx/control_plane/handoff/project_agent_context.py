"""Thin Python adapter for TS-owned project-agent handoff context assembly."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, cast

from ...handoff_budget import build_handoff_interface_budget, handoff_budget_contract
from ..effect_runtime import EffectRuntimeRejected, effect_runtime_result
from .delivery_contract import handoff_delivery_contract, handoff_delivery_contract_summary
from .handoff_fragments import build_handoff_shard_manifest, split_handoff_text
from .review_packet_context import project_agent_replan_context, project_asset_source_line


def _project(op: str, **params: Any) -> Any:
    try:
        return effect_runtime_result("handoff.project_agent_context.project", {"op": op, **params})
    except EffectRuntimeRejected as exc:
        raise ValueError(str(exc)) from None


def _status_refs(status_payload: dict[str, Any]) -> dict[str, Any]:
    return {"registry": status_payload.get("registry"), "runtime_root": status_payload.get("runtime_root")}


def redact_local_absolute_paths(value: str) -> str:
    return cast(str, _project("redact_local_absolute_paths", value=value))


def compact_packet_text(value: str, limit: int = 180) -> str:
    return cast(str, _project("compact_packet_text", value=value, limit=limit))


def compact_shell_command(command: str) -> str:
    return cast(str, _project("compact_shell_command", command=command))


def command_block(command: str | None, *, compact: bool = False) -> str:
    return cast(str, _project("command_block", command=command, compact=compact))


def compact_last_bash_command_block(text: str) -> str:
    return cast(str, _project("compact_last_bash_command_block", text=text))


def normalize_project_agent_handoff_text(text: str) -> str:
    return cast(str, _project("normalize_handoff_text", text=text, budget=handoff_budget_contract()))


def build_status_command(status_payload: dict[str, Any]) -> str:
    return cast(str, _project("build_status_command", status_payload=_status_refs(status_payload)))


def build_history_command(status_payload: dict[str, Any], goal_id: str) -> str:
    return cast(str, _project("build_history_command", status_payload=_status_refs(status_payload), goal_id=goal_id))


def build_read_only_map_command(status_payload: dict[str, Any], goal_id: str) -> str:
    return cast(
        str, _project("build_read_only_map_command", status_payload=_status_refs(status_payload), goal_id=goal_id)
    )


def build_quota_should_run_command(status_payload: dict[str, Any], goal_id: str) -> str:
    return cast(
        str, _project("build_quota_should_run_command", status_payload=_status_refs(status_payload), goal_id=goal_id)
    )


def find_goal(status_payload: dict[str, Any], goal_id: str) -> dict[str, Any] | None:
    run_history = status_payload.get("run_history")
    if not isinstance(run_history, dict):
        return None
    return next((g for g in run_history.get("goals") or [] if isinstance(g, dict) and g.get("id") == goal_id), None)


def find_queue_item(status_payload: dict[str, Any], goal_id: str) -> dict[str, Any] | None:
    queue = status_payload.get("attention_queue")
    if not isinstance(queue, dict):
        return None
    return next((i for i in queue.get("items") or [] if isinstance(i, dict) and i.get("goal_id") == goal_id), None)


def handoff_followthrough_summary(item: dict[str, Any] | None) -> str | None:
    return cast(str | None, _project("handoff_followthrough_summary", item=item))


def authority_material_summary(goal: dict[str, Any] | None) -> str | None:
    return cast(str | None, _project("authority_material_summary", goal=goal))


def latest_run(goal: dict[str, Any] | None) -> dict[str, Any] | None:
    return cast(dict[str, Any] | None, _project("latest_run", goal=goal))


def infer_action_kind(item: dict[str, Any] | None, goal: dict[str, Any] | None) -> str:
    return cast(str, _project("infer_action_kind", item=item, goal=goal))


def project_agent_command(
    status_payload: dict[str, Any], goal_id: str, kind: str, item: dict[str, Any] | None, goal: dict[str, Any] | None = None,
) -> str:
    return cast(
        str,
        _project("project_agent_command", status_payload=_status_refs(status_payload), goal_id=goal_id, kind=kind, item=item, goal=goal),
    )


def target_goal_guard(goal_id: str) -> str:
    return cast(str, _project("target_goal_guard", goal_id=goal_id))


def agent_context_rule() -> str:
    return cast(str, _project("agent_context_rule"))


def operator_gate_approved_handoff(item: dict[str, Any] | None, goal: dict[str, Any] | None) -> bool:
    return cast(bool, _project("operator_gate_approved_handoff", item=item, goal=goal))


def connected_delivery_handoff(item: dict[str, Any] | None, goal: dict[str, Any] | None = None) -> bool:
    return cast(bool, _project("connected_delivery_handoff", item=item, goal=goal))


_CONNECTED_DELIVERY_BOUNDARY_LINE = (
    "执行边界：先执行下面 quota guard；若 should_run=true，读取 active state/status/goal_boundary/execution_profile 后，"
    "选择一个 write_scope 内的 bounded delivery segment，可改文件、验证、写回、spend。"
)


def project_agent_section(
    kind: str, command: str, goal_id: str, *,
    agent_todo_text: str | None = None, agent_todo_items: list[str] | None = None,
    authority_summary: str | None = None, project_asset_source_text: str | None = None,
    agent_member_text: str | None = None, handoff_followthrough_text: str | None = None,
    handoff_delivery_contract_text: str | None = None, replan_context: dict[str, Any] | None = None,
    approved_operator_gate: bool = False, connected_delivery: bool = False,
) -> str:
    return cast(
        str,
        _project(
            "project_agent_section", kind=kind, command=command, goal_id=goal_id,
            agent_todo_text=agent_todo_text, agent_todo_items=agent_todo_items,
            authority_summary=authority_summary, project_asset_source_text=project_asset_source_text,
            agent_member_text=agent_member_text, handoff_followthrough_text=handoff_followthrough_text,
            handoff_delivery_contract_text=handoff_delivery_contract_text, replan_context=replan_context,
            approved_operator_gate=approved_operator_gate, connected_delivery=connected_delivery,
            connected_delivery_boundary_line=_CONNECTED_DELIVERY_BOUNDARY_LINE,
            budget=handoff_budget_contract(),
        ),
    )


@dataclass(frozen=True)
class ProjectAgentContext:
    """Current source facts and their existing bounded display projections."""

    goal_id: str
    item: dict[str, Any] | None
    goal: dict[str, Any] | None
    kind: str
    command: str
    agent_todo_items: list[str]
    asset_source: str
    member: dict[str, Any] | None
    member_summary: str | None
    authority_summary: str | None
    followthrough_summary: str | None
    delivery_contract: dict[str, Any] | None
    replan_context: dict[str, Any] | None
    approved_handoff: bool
    delivery_handoff: bool

    @property
    def agent_todo_text(self) -> str | None:
        return self.agent_todo_items[0] if self.agent_todo_items else None

    @property
    def effective_kind(self) -> str:
        return "codex" if self.approved_handoff else self.kind

    def payload(self) -> dict[str, Any]:
        text = project_agent_section(
            self.kind, self.command, self.goal_id,
            agent_todo_text=self.agent_todo_text, agent_todo_items=self.agent_todo_items,
            authority_summary=self.authority_summary,
            project_asset_source_text=project_asset_source_line(self.asset_source),
            agent_member_text=self.member_summary, handoff_followthrough_text=self.followthrough_summary,
            handoff_delivery_contract_text=handoff_delivery_contract_summary(self.delivery_contract),
            replan_context=self.replan_context, approved_operator_gate=self.approved_handoff,
            connected_delivery=self.delivery_handoff,
        )
        status = self.item.get("status") if self.item else (self.goal.get("status") if self.goal else None)
        result: dict[str, Any] = {
            "ok": True, "goal_id": self.goal_id, "kind": self.effective_kind,
            "waiting_on": self.item.get("waiting_on") if self.item else None, "status": status,
            "project_agent_command": self.command, "project_agent_handoff": text,
            "operator_gate_approved_handoff": self.approved_handoff, "connected_delivery_handoff": self.delivery_handoff,
            "agent_todo_text": self.agent_todo_text, "agent_todo_items": self.agent_todo_items,
            "agent_member": self.member, "agent_member_summary": self.member_summary,
            "authority_summary": self.authority_summary, "handoff_followthrough_summary": self.followthrough_summary,
            "handoff_delivery_contract": self.delivery_contract, "replan_context": self.replan_context,
            "handoff_interface_budget": build_handoff_interface_budget(text), "project_asset_source": self.asset_source,
        }
        shards = split_handoff_text(text)
        if len(shards) > 1:
            result["project_agent_handoff_fragments"] = shards
            result["handoff_fragment_manifest"] = build_handoff_shard_manifest(text, shards)
        return result


def assemble_project_agent_context(
    status_payload: dict[str, Any], *, goal_id: str, action_kind: str | None = None,
) -> ProjectAgentContext:
    item, goal = find_queue_item(status_payload, goal_id), find_goal(status_payload, goal_id)
    narrow = {
        **_status_refs(status_payload),
        "attention_queue": {"items": [item] if item is not None else []},
        "run_history": {"goals": [goal] if goal is not None else []},
    }
    assembled = cast(dict[str, Any], _project("assemble", status_payload=narrow, goal_id=goal_id, action_kind=action_kind))
    return ProjectAgentContext(
        goal_id=assembled["goal_id"], item=item, goal=goal, kind=assembled["kind"],
        command=assembled["command"], agent_todo_items=assembled["agent_todo_items"],
        asset_source=assembled["asset_source"], member=assembled["member"],
        member_summary=assembled["member_summary"], authority_summary=assembled["authority_summary"],
        followthrough_summary=assembled["followthrough_summary"],
        delivery_contract=handoff_delivery_contract(item),
        replan_context=project_agent_replan_context(goal_id, item, status_payload),
        approved_handoff=assembled["approved_handoff"], delivery_handoff=assembled["delivery_handoff"],
    )


def build_project_agent_handoff(
    status_payload: dict[str, Any], *, goal_id: str, action_kind: str | None = None,
) -> dict[str, Any]:
    try:
        return assemble_project_agent_context(status_payload, goal_id=goal_id, action_kind=action_kind).payload()
    except ValueError as exc:
        return {"ok": False, "goal_id": goal_id, "error": str(exc)}
