"""Thin control-plane facade for Turn workflow-skill discovery, loading, and prompt routing."""
from __future__ import annotations

from collections.abc import Mapping, Sequence

from ...workflow_skill_install import (
    discover_turn_workflow_skills,
    ensure_turn_codex_workflow_skills,
)
from ..quota.execution_prompt_rules import WORKFLOW_SKILLS_ROUTING_RULE

__all__ = [
    "discover_turn_workflow_skills",
    "ensure_turn_codex_workflow_skills",
    "format_turn_workflow_skills_prompt_block",
]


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
