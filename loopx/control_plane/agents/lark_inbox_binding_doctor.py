"""Advisory doctor check for drifted or unavailable Lark event inbox config bindings."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
import shlex
from typing import Any

from ...history import load_registry
from ..operator_inbox_binding import operator_inbox_binding


def _format_rebind_preview_command(
    *,
    registry_path: Path,
    runtime_root: Path,
    goal_id: str,
    config_path: str,
    agent_id: str | None = None,
) -> str:
    parts = [
        "loopx",
        "--registry",
        shlex.quote(str(registry_path.resolve())),
        "--runtime-root",
        shlex.quote(str(runtime_root.resolve())),
        "configure-goal",
        "--goal-id",
        shlex.quote(goal_id),
        "--lark-event-inbox-config",
        shlex.quote(config_path),
    ]
    if agent_id:
        parts.extend(["--lark-event-inbox-agent-id", shlex.quote(agent_id)])
    return " ".join(parts)


def _iter_enabled_inbox_bindings(
    goal: Mapping[str, Any],
) -> list[tuple[str | None, Mapping[str, Any]]]:
    control_plane = goal.get("control_plane")
    if not isinstance(control_plane, Mapping):
        return []
    bindings: list[tuple[str | None, Mapping[str, Any]]] = []
    goal_inbox = control_plane.get("lark_event_inbox")
    if isinstance(goal_inbox, Mapping) and goal_inbox.get("enabled") is True:
        bindings.append((None, goal_inbox))
    agent_inboxes = control_plane.get("lark_event_inboxes")
    if isinstance(agent_inboxes, Mapping):
        for agent_id, row in sorted(agent_inboxes.items()):
            if isinstance(agent_id, str) and agent_id.strip() and isinstance(row, Mapping):
                if row.get("enabled") is True:
                    bindings.append((agent_id.strip(), row))
    return bindings


def _scan_lark_inbox_bindings(
    *,
    registry_path: Path | None,
    goal_id: str | None = None,
    agent_ids: Sequence[str] | None = None,
) -> list[dict[str, Any]]:
    """Inspect enabled Lark event inbox bindings via canonical load_registry."""
    if registry_path is None:
        return []
    try:
        if not registry_path.is_file():
            return []
        doc = load_registry(registry_path)
    except Exception:
        return []
    goals = doc.get("goals") if isinstance(doc, Mapping) else None
    if not isinstance(goals, list):
        return []
    allowed_agents = (
        {str(item).strip() for item in agent_ids if str(item).strip()}
        if agent_ids is not None
        else None
    )
    observations: list[dict[str, Any]] = []
    for goal in goals:
        if not isinstance(goal, Mapping):
            continue
        if str(goal.get("status") or "active").strip().lower() != "active":
            continue
        current_goal_id = str(goal.get("id") or "").strip()
        if not current_goal_id:
            continue
        if goal_id is not None and current_goal_id != goal_id:
            continue
        repo_raw = str(goal.get("repo") or "").strip()
        if not repo_raw:
            continue
        project = Path(repo_raw).expanduser()
        if not project.is_absolute():
            project = (registry_path.resolve().parent.parent / project).resolve()
        for agent_id, cfg in _iter_enabled_inbox_bindings(goal):
            if allowed_agents is not None and agent_id is not None and agent_id not in allowed_agents:
                continue
            config_path = str(cfg.get("config_path") or "").strip()
            if not config_path:
                continue
            status = operator_inbox_binding(
                project=project,
                config_path=config_path,
                expected_digest=cfg.get("config_digest"),
            )
            if status["binding_verified"] is True:
                effective_state = "verified"
                problem = False
            elif status["config_available"] is not True:
                effective_state = "unavailable"
                problem = True
            elif status["attention_required"] is True:
                effective_state = str(status["status"])
                problem = True
            else:
                effective_state = "unbound"
                problem = False
            target = f"{current_goal_id}/{agent_id}" if agent_id else current_goal_id
            observations.append(
                {
                    "target": target,
                    "goal_id": current_goal_id,
                    "agent_id": agent_id,
                    "config_path": config_path,
                    "status": effective_state,
                    "problem": problem,
                }
            )
    return observations


def inspect_goal_lark_inbox_binding_drifts(
    *,
    registry_path: Path | None,
    goal_id: str,
    agent_ids: Sequence[str] | None = None,
) -> list[dict[str, Any]]:
    """Return public-safe drifted/unavailable Lark inbox binding findings for one active Goal."""
    return [
        {
            "target": row["target"],
            "goal_id": row["goal_id"],
            "agent_id": row["agent_id"],
            "status": row["status"],
            "blocker": "agent_lark_inbox_config_binding_drift",
        }
        for row in _scan_lark_inbox_bindings(
            registry_path=registry_path,
            goal_id=goal_id,
            agent_ids=agent_ids,
        )
        if row["problem"] is True
    ]


def build_lark_inbox_binding_doctor_check(
    *,
    registry_path: Path | None,
    runtime_root: Path,
) -> dict[str, Any] | None:
    """Detect Lark inbox config_digest drift that silently disables @Bot steering wakeup."""
    observations = _scan_lark_inbox_bindings(registry_path=registry_path)
    if not observations or registry_path is None:
        return None
    problems = [row for row in observations if row["problem"] is True]
    verified_count = sum(1 for row in observations if row["status"] == "verified")
    unbound_count = sum(1 for row in observations if row["status"] == "unbound")
    if not problems:
        parts: list[str] = []
        if verified_count:
            parts.append(f"verified {verified_count}")
        if unbound_count:
            parts.append(f"unbound {unbound_count} (file present, no digest pinned)")
        return {
            "id": "lark_inbox_binding_integrity",
            "required": False,
            "ok": True,
            "detail": (
                f"Lark event inbox config bindings: {', '.join(parts)} "
                "against current project-local files"
            ),
        }
    summary = ", ".join(f"{item['target']} ({item['status']})" for item in problems[:4])
    if len(problems) > 4:
        summary += f", +{len(problems) - 4} more"
    first = problems[0]
    first_preview = _format_rebind_preview_command(
        registry_path=registry_path,
        runtime_root=runtime_root,
        goal_id=str(first["goal_id"]),
        config_path=str(first["config_path"]),
        agent_id=first["agent_id"],
    )
    return {
        "id": "lark_inbox_binding_integrity",
        "required": False,
        "ok": False,
        "detail": (
            f"Lark event inbox binding drift disables @Bot reply wakeup for: {summary}. "
            f"Preview rebind: {first_preview}"
        ),
    }
