#!/usr/bin/env python3
"""Goal-mode context resolution — registry-driven, mirroring the Codex model.

LoopX's registry (``.loopx/registry.json``) is the single source of truth for the
project's goal (goal_id / agent / scope), exactly as on Codex. We resolve it by
walking up from cwd to the nearest ``.loopx/`` (or legacy ``.goal-harness/``)
registry — so two sessions in different projects are independent, and two
sessions in the SAME project share the one goal.

"Goal-mode ON / armed" for a project = a ``.claude/loop.md`` exists (written by
``/loopx <task>``). That file is the per-iteration protocol that Claude Code's
native ``/loop`` runs; its presence means loopx is driving this project. The
OPTIONAL PreToolUse hook + statusline gate on this, so they only act where loopx
is actually active. ``LOOPX_GOAL_FORCE=1`` forces armed=true for tests.
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from loopx.goal_mode_context import (  # noqa: E402
    find_registry as _find_registry,
    first_registered_agent,
    project_root_for as _project_root_for,
    resolve_goal_context,
)

_ARMED_RE = re.compile(r"<!--\s*loopx:armed\s*(\{.*?\})\s*-->")


def find_registry(cwd) -> Path | None:
    """Nearest ancestor of cwd (inclusive) holding a registry.json, else None."""
    return _find_registry(cwd)


def project_root_for(cwd) -> Path | None:
    return _project_root_for(cwd)


def _agent_of(goal: dict):
    return first_registered_agent(goal)


def loop_md_path(project_root) -> Path:
    return Path(project_root) / ".claude" / "loop.md"


def read_armed_goal(project_root) -> dict | None:
    """The goal_id/agent_id that `/loopx` armed for THIS project, parsed from the
    `loopx:armed` marker it writes at the top of `.claude/loop.md`. None if the
    project isn't armed or the marker is absent/unparseable.

    This is what lets goal_context resolve the *armed* goal rather than guessing
    by registry order, so a multi-goal repo gates/claims/completes the goal the
    user actually set up."""
    if not project_root:
        return None
    try:
        text = loop_md_path(project_root).read_text(encoding="utf-8")
    except Exception:
        return None
    m = _ARMED_RE.search(text)
    if not m:
        return None
    try:
        d = json.loads(m.group(1))
    except Exception:
        return None
    if not isinstance(d, dict):
        return None
    goal_id = d.get("goal_id")
    agent_id = d.get("agent_id")
    if not isinstance(goal_id, str) or not goal_id.strip():
        return None
    if agent_id is not None and (not isinstance(agent_id, str) or not agent_id.strip()):
        return None
    armed = {"goal_id": goal_id.strip()}
    if isinstance(agent_id, str) and agent_id.strip():
        armed["agent_id"] = agent_id.strip()
    return armed


def goal_context(cwd) -> dict | None:
    """The current project's goal, read live from the registry. None if no goal.

    Returns goal_id, registry path, agent_id, write_scope (the goal's repo), and
    project_root — everything the hooks / MCP / statusline need. When the project
    is validly armed (`.claude/loop.md` carries a `loopx:armed` marker matching
    a registered Goal and Agent), the marker's binding is authoritative;
    otherwise we fall back to the registry's registered Goal/Agent without
    adopting an unregistered agent from a broken marker."""
    root = project_root_for(cwd)
    armed = read_armed_goal(root) if root else None
    if armed:
        bound = resolve_goal_context(
            cwd,
            preferred_goal_id=armed.get("goal_id"),
            preferred_agent_id=armed.get("agent_id"),
            require_preferred_binding=True,
        )
        if bound is not None:
            return bound
        return resolve_goal_context(cwd, preferred_goal_id=armed.get("goal_id"))
    return resolve_goal_context(cwd)


def active_context(cwd) -> dict | None:
    """goal_context for cwd, but only when goal-mode is validly armed; else None.

    An ordinary native Claude `.claude/loop.md` (without a `loopx:armed` marker)
    or a marker that does not bind a registered Goal and Agent stays disarmed.
    """
    if os.environ.get("LOOPX_GOAL_FORCE") == "1":
        return goal_context(cwd)
    root = project_root_for(cwd)
    if not root:
        return None
    armed = read_armed_goal(root)
    if not armed:
        return None
    return resolve_goal_context(
        cwd,
        preferred_goal_id=armed.get("goal_id"),
        preferred_agent_id=armed.get("agent_id"),
        require_preferred_binding=True,
    )


def is_armed(project_root) -> bool:
    """Armed = `.claude/loop.md` carries a valid LoopX Goal+Agent binding, or forced."""
    if os.environ.get("LOOPX_GOAL_FORCE") == "1":
        return True
    if not project_root:
        return False
    return active_context(project_root) is not None
