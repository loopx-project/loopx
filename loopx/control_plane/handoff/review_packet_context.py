"""Thin Python adapter for TS-owned review-packet handoff context read models."""
from __future__ import annotations

from typing import Any, cast

from ..effect_runtime import effect_runtime_result
from ..goals.acceptance_readback import configured_checks


def _project(op: str, **params: Any) -> Any:
    return effect_runtime_result("handoff.project_agent_context.project", {"op": op, **params})


def compact_packet_text(value: str, limit: int = 180) -> str:
    return cast(str, _project("compact_packet_text", value=str(value), limit=limit))


def handoff_todo_priority_rank(text: str) -> int:
    return cast(int, _project("handoff_todo_priority_rank", text=text))


def handoff_todo_task_rank(item: dict[str, Any], text: str) -> int:
    return cast(int, _project("handoff_todo_task_rank", item=item, text=text))


def handoff_todo_rank(item: dict[str, Any], text: str, ordinal: int) -> tuple[int, int, int]:
    r = cast(list[int], _project("handoff_todo_rank", item=item, text=text, ordinal=ordinal))
    return (r[0], r[1], r[2])


def open_todo_texts(todos: Any, *, limit: int = 3, rank_for_handoff: bool = False) -> list[str]:
    return cast(list[str], _project("open_todo_texts", todos=todos, limit=limit, rank_for_handoff=rank_for_handoff))


def todo_text_from_project_asset(item: dict[str, Any] | None, key: str) -> str | None:
    items = todo_texts_from_project_asset(item, key, limit=1)
    return items[0] if items else None


def todo_texts_from_project_asset(item: dict[str, Any] | None, key: str, *, limit: int = 3) -> list[str]:
    return cast(list[str], _project("todo_texts_from_project_asset", item=item, key=key, limit=limit))


def agent_lane_todo_text(item: dict[str, Any] | None) -> str | None:
    return cast(str | None, _project("agent_lane_todo_text", item=item))


def agent_todo_texts_for_handoff(item: dict[str, Any] | None, *, limit: int = 3) -> list[str]:
    return cast(list[str], _project("agent_todo_texts_for_handoff", item=item, limit=limit))


def agent_member_from_item(item: dict[str, Any] | None) -> dict[str, Any] | None:
    return cast(dict[str, Any] | None, _project("agent_member_from_item", item=item))


def agent_member_summary(item: dict[str, Any] | None) -> str | None:
    return cast(str | None, _project("agent_member_summary", item=item))


def project_agent_replan_context(
    goal_id: str, item: dict[str, Any] | None, status_payload: dict[str, Any],
) -> dict[str, Any] | None:
    from ..work_items.replan_context_codec import project_replan_context

    member = agent_member_from_item(item)
    agent_id = str(member.get("agent_id") or "").strip() if member else ""
    if not agent_id:
        return None
    asset = (item or {}).get("project_asset") or {}
    acceptance = next(
        (
            candidate
            for candidate in (
                (item or {}).get("goal_acceptance_contract"),
                asset.get("goal_acceptance_contract"),
                ((item or {}).get("agent_todos") or {}).get("goal_acceptance_contract"),
                (asset.get("agent_todos") or {}).get("goal_acceptance_contract"),
            )
            if configured_checks(candidate) is not None
        ),
        None,
    )
    return project_replan_context(
        goal_id=goal_id, agent_id=agent_id, runs=(), source_status=status_payload, goal_acceptance_contract=acceptance,
    )


def project_asset_source(item: dict[str, Any] | None) -> str:
    return cast(str, _project("project_asset_source", item=item))


def project_asset_source_line(source: str) -> str:
    return cast(str, _project("project_asset_source_line", source=source))
