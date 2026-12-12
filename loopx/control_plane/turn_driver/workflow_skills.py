"""Thin control-plane facade for Turn workflow-skill discovery, loading, and prompt routing."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
import sys

from ...workflow_skill_install import (
    discover_turn_workflow_skills,
    ensure_turn_codex_workflow_skills,
)
from ..quota.execution_prompt_rules import WORKFLOW_SKILLS_ROUTING_RULE

__all__ = [
    "discover_turn_workflow_skills",
    "ensure_turn_codex_workflow_skills",
    "format_turn_workflow_skills_prompt_block",
    "prepare_codex_workflow_skills",
]


def prepare_codex_workflow_skills(codex_home: Path) -> None:
    """Surface incomplete skills without changing the launch profile or stdout protocol."""
    result = ensure_turn_codex_workflow_skills(codex_home)
    if result["status"] == "repair_required":
        # Installer errors can contain private paths. Only report packaged ids.
        missing = ", ".join(result["incomplete_skill_ids"])
        print(
            f"LoopX workflow skills repair_required ({missing}). "
            "Check skill directory permissions and restore missing SKILL.md files. "
            "Continuing with the available skills.",
            file=sys.stderr,
        )


def managed_todo_read(context: Mapping[str, object], goal_ref: object) -> str | None:
    """Render only the checked local context, never a default registry or an inferred agent."""
    from ...command_invocation import current_loopx_cli_argv
    from ...install_contract import render_host_cli_command
    from ..work_items.action_selection_contract import candidate_discovery_argv

    identity = context.get("agent_identity")
    if not isinstance(identity, Mapping):
        return None
    agent, goal = identity.get("agent_id"), context.get("goal_id")
    registry, runtime = context.get("registry"), context.get("runtime_root")
    if not (isinstance(goal, str) and goal and isinstance(agent, str) and agent
            and isinstance(registry, str) and Path(registry).is_absolute()
            and isinstance(runtime, str) and Path(runtime).is_absolute()):
        return None
    argv = [*current_loopx_cli_argv(), "--registry", registry, "--runtime-root", runtime,
            "--format", "json", *candidate_discovery_argv(goal), "--agent-id", agent]
    if goal_ref is not None:
        if not isinstance(goal_ref, Mapping) or goal_ref.get("goal_id") != goal:
            return None
        instance = goal_ref.get("goal_instance_id")
        if not isinstance(instance, str) or not instance:
            return None
        argv.extend(["--goal-instance-id", instance])
    return render_host_cli_command(argv)


def format_turn_workflow_skills_prompt_block(
    *,
    skills: Sequence[Mapping[str, str]] | None = None,
    include_catalog: bool = False,
) -> str:
    """Format deterministic, public-safe workflow-skill routing (and optional catalog)."""
    if not include_catalog or not skills:
        return WORKFLOW_SKILLS_ROUTING_RULE
    lines = [WORKFLOW_SKILLS_ROUTING_RULE, "Loaded LoopX workflow skills (public-safe catalog):"]
    for item in skills:
        skill_id = str(item.get("skill_id") or "").strip()
        if skill_id:
            desc = str(item.get("description") or "").strip()
            lines.append(f"- {skill_id}: {desc}" if desc else f"- {skill_id}")
    return "\n".join(lines)
