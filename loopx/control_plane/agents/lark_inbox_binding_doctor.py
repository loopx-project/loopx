"""Advisory doctor check for drifted or unavailable Lark event inbox config bindings."""
from __future__ import annotations

from collections.abc import Mapping
import json
from pathlib import Path
import shlex
from typing import Any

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


def inspect_goal_lark_inbox_binding_drifts(
    *,
    registry_path: Path,
    goal_id: str,
    agent_ids: list[str] | tuple[str, ...] | None = None,
) -> list[dict[str, Any]]:
    """Return public-safe drifted/unavailable Lark inbox binding findings for one active Goal."""
    if not registry_path.is_file():
        return []
    try:
        doc = json.loads(registry_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    goals = doc.get("goals")
    if not isinstance(goals, list):
        return []
    allowed_agents = (
        {str(item).strip() for item in agent_ids if str(item).strip()}
        if agent_ids is not None
        else None
    )
    drifted: list[dict[str, Any]] = []
    for goal in goals:
        if not isinstance(goal, Mapping):
            continue
        if str(goal.get("id") or "").strip() != goal_id:
            continue
        if str(goal.get("status") or "active").strip().lower() != "active":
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
            if status["attention_required"] is True:
                target = f"{goal_id}/{agent_id}" if agent_id else goal_id
                drifted.append(
                    {
                        "target": target,
                        "goal_id": goal_id,
                        "agent_id": agent_id,
                        "status": str(status["status"]),
                        "blocker": "agent_lark_inbox_config_binding_drift",
                    }
                )
    return drifted


def build_lark_inbox_binding_doctor_check(
    *,
    registry_path: Path,
    runtime_root: Path,
) -> dict[str, Any] | None:
    """Detect Lark inbox config_digest drift that silently disables @Bot steering wakeup."""
    if not registry_path.is_file():
        return None
    try:
        doc = json.loads(registry_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    goals = doc.get("goals")
    if not isinstance(goals, list):
        return None

    checked_count = 0
    drifted: list[dict[str, str]] = []
    for goal in goals:
        if not isinstance(goal, Mapping):
            continue
        if str(goal.get("status") or "active").strip().lower() != "active":
            continue
        goal_id = str(goal.get("id") or "").strip()
        repo_raw = str(goal.get("repo") or "").strip()
        if not goal_id or not repo_raw:
            continue
        project = Path(repo_raw).expanduser()
        if not project.is_absolute():
            project = (registry_path.resolve().parent.parent / project).resolve()
        for agent_id, cfg in _iter_enabled_inbox_bindings(goal):
            config_path = str(cfg.get("config_path") or "").strip()
            if not config_path:
                continue
            checked_count += 1
            status = operator_inbox_binding(
                project=project,
                config_path=config_path,
                expected_digest=cfg.get("config_digest"),
            )
            if status["attention_required"] is True:
                target = f"{goal_id}/{agent_id}" if agent_id else goal_id
                drifted.append(
                    {
                        "target": target,
                        "status": str(status["status"]),
                        "preview": _format_rebind_preview_command(
                            registry_path=registry_path,
                            runtime_root=runtime_root,
                            goal_id=goal_id,
                            config_path=config_path,
                            agent_id=agent_id,
                        ),
                    }
                )

    if checked_count == 0:
        return None
    if not drifted:
        return {
            "id": "lark_inbox_binding_integrity",
            "required": False,
            "ok": True,
            "detail": (
                f"verified {checked_count} enabled Lark event inbox config binding(s) "
                "against current project-local files"
            ),
        }
    summary = ", ".join(f"{item['target']} ({item['status']})" for item in drifted[:4])
    if len(drifted) > 4:
        summary += f", +{len(drifted) - 4} more"
    first_preview = drifted[0]["preview"]
    return {
        "id": "lark_inbox_binding_integrity",
        "required": False,
        "ok": False,
        "detail": (
            f"Lark event inbox binding drift disables @Bot reply wakeup for: {summary}. "
            f"Preview rebind: {first_preview}"
        ),
    }
